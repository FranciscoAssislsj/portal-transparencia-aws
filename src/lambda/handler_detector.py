"""
Lambda DETECTOR — dispara o pipeline sozinho quando a API publica um mês novo.

A API do Portal da Transparência não tem webhook,
então um agendador (EventBridge Scheduler) chama esta função 1x por dia e ela
DECIDE se vale a pena iniciar a state machine `transparencia-ingestao`.

Fluxo de uma invocação (barata: no máximo 1 request à API):
  1. descobre o ÚLTIMO mês processado (maior ano=/mes= que tem _SUCCESS no S3)
  2. calcula o mês CANDIDATO (+1, com virada de ano: dez -> jan)
  3. candidato já tem _SUCCESS?            -> não faz nada (ja_processado)
  4. há execução RUNNING na state machine? -> não faz nada (execucao_em_andamento)
  5. SONDA a API com 1 município de referência:
       resposta vazia                      -> não faz nada (mes_ainda_nao_publicado)
  6. StartExecution com name = "bolsa-familia-AAAAMM"
       (Standard rejeita name repetido => ExecutionAlreadyExists => no máximo
        1 execução por mês, mesmo que o detector rode 10x no dia)

Cada invocação termina com UMA linha de log JSON com o campo "decisao".

Variáveis de ambiente:
  BUCKET              bucket do data lake
  STATE_MACHINE_ARN   ARN da state machine transparencia-ingestao
  SECRET_NAME         segredo da chave da API (padrão portal-transparencia/chave-api-dados)
  CODIGO_IBGE_REF     município-sentinela (padrão 3550308 = São Paulo/SP)
  MES_INICIAL         AAAAMM usado como candidato se nenhum mês tiver _SUCCESS (padrão 202604)

Evento (tudo opcional — útil para testes):
  {}                                  uso normal (o Scheduler manda isso)
  {"ano": 2026, "mes": 4}             força o mês candidato
  {"ultimo_processado": "202612"}     finge que o último mês foi esse (teste de virada de ano)
  {"dry_run": true}                   decide tudo, mas NÃO chama StartExecution

Sem dependências externas: usa só a biblioteca padrão (urllib) + boto3 do runtime,
então NÃO precisa de Layer.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request

BASE_URL = "https://api.portaldatransparencia.gov.br/api-de-dados"
ENDPOINT = "/novo-bolsa-familia-por-municipio"
PREFIXO_RAW = "raw/bolsa_familia/"

SECRET_NAME = os.environ.get("SECRET_NAME", "portal-transparencia/chave-api-dados")
CODIGO_IBGE_REF = os.environ.get("CODIGO_IBGE_REF", "3550308")  # São Paulo/SP
MES_INICIAL = os.environ.get("MES_INICIAL", "202604")

_RE_PARTICAO = re.compile(r"ano=(\d{4})/mes=(\d{2})/$")


# --------------------------------------------------------------------------- #
# Lógica pura (sem AWS) — fácil de testar
# --------------------------------------------------------------------------- #
def proximo_mes(ano: int, mes: int) -> tuple[int, int]:
    """Mês seguinte, com virada de ano (2026-12 -> 2027-01)."""
    return (ano + 1, 1) if mes == 12 else (ano, mes + 1)


def parse_aaaamm(valor: str) -> tuple[int, int]:
    """'202604' -> (2026, 4)."""
    valor = str(valor)
    if len(valor) != 6 or not valor.isdigit():
        raise ValueError(f"mês inválido: {valor!r} (use AAAAMM)")
    ano, mes = int(valor[:4]), int(valor[4:6])
    if not 1 <= mes <= 12:
        raise ValueError(f"mês inválido: {valor!r} (use AAAAMM)")
    return ano, mes


def nome_execucao(ano: int, mes: int) -> str:
    """Nome determinístico = chave de idempotência da execução."""
    return f"bolsa-familia-{ano}{mes:02d}"


# --------------------------------------------------------------------------- #
# S3 — só ListObjectsV2 (a role só precisa de s3:ListBucket no prefixo raw/)
# --------------------------------------------------------------------------- #
def _listar_subpastas(s3, bucket: str, prefixo: str) -> list[str]:
    pastas = []
    paginador = s3.get_paginator("list_objects_v2")
    for pagina in paginador.paginate(Bucket=bucket, Prefix=prefixo, Delimiter="/"):
        pastas += [p["Prefix"] for p in pagina.get("CommonPrefixes", [])]
    return pastas


def tem_success(s3, bucket: str, ano: int, mes: int) -> bool:
    key = f"{PREFIXO_RAW}ano={ano}/mes={mes:02d}/_SUCCESS"
    resp = s3.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1)
    return any(o["Key"] == key for o in resp.get("Contents", []))


def ultimo_mes_processado(s3, bucket: str) -> tuple[int, int] | None:
    """Maior (ano, mes) que tem _SUCCESS. Lista só as pastas ano=/mes= (poucas
    chamadas), em vez de varrer os ~5.571 JSONs de cada mês."""
    meses = []
    for pasta_ano in _listar_subpastas(s3, bucket, PREFIXO_RAW):
        for pasta_mes in _listar_subpastas(s3, bucket, pasta_ano):
            m = _RE_PARTICAO.search(pasta_mes)
            if m:
                meses.append((int(m.group(1)), int(m.group(2))))
    for ano, mes in sorted(meses, reverse=True):
        if tem_success(s3, bucket, ano, mes):
            return ano, mes
    return None


# --------------------------------------------------------------------------- #
# Step Functions
# --------------------------------------------------------------------------- #
def ha_execucao_rodando(sfn, state_machine_arn: str) -> str | None:
    resp = sfn.list_executions(
        stateMachineArn=state_machine_arn, statusFilter="RUNNING", maxResults=1
    )
    execs = resp.get("executions", [])
    return execs[0]["name"] if execs else None


# --------------------------------------------------------------------------- #
# API — a sonda (1 GET)
# --------------------------------------------------------------------------- #
def ler_chave(secrets) -> str:
    segredo = secrets.get_secret_value(SecretId=SECRET_NAME)["SecretString"]
    try:  # aceita string pura ou JSON {"chave-api-dados": "..."} (igual ao worker)
        segredo = json.loads(segredo).get("chave-api-dados", segredo)
    except (json.JSONDecodeError, AttributeError):
        pass
    return segredo


def mes_publicado(chave: str, ano: int, mes: int, codigo_ibge: str = CODIGO_IBGE_REF) -> bool:
    """True se a API já tem dado do mês para o município de referência."""
    params = urllib.parse.urlencode(
        {"mesAno": f"{ano}{mes:02d}", "codigoIbge": codigo_ibge, "pagina": 1}
    )
    req = urllib.request.Request(
        f"{BASE_URL}{ENDPOINT}?{params}",
        headers={"accept": "application/json", "chave-api-dados": chave},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:  # 4xx/5xx => exceção => falha visível
        dados = json.loads(resp.read() or b"[]")
    return bool(dados)


# --------------------------------------------------------------------------- #
# Handler
# --------------------------------------------------------------------------- #
def decidir(event: dict, s3, sfn, secrets, bucket: str, state_machine_arn: str,
            sonda=mes_publicado) -> dict:
    event = event or {}
    dry_run = bool(event.get("dry_run", False))
    log: dict = {"dry_run": dry_run}

    # 1-2. último processado -> candidato
    if "ano" in event and "mes" in event:
        ano, mes = int(event["ano"]), int(event["mes"])
        log["origem_candidato"] = "evento"
    else:
        if "ultimo_processado" in event:
            ultimo = parse_aaaamm(event["ultimo_processado"])
            log["origem_candidato"] = "evento.ultimo_processado"
        else:
            ultimo = ultimo_mes_processado(s3, bucket)
            log["origem_candidato"] = "s3._SUCCESS"
        if ultimo is None:
            ano, mes = parse_aaaamm(MES_INICIAL)
            log["origem_candidato"] = "MES_INICIAL"
        else:
            log["ultimo_processado"] = f"{ultimo[0]}{ultimo[1]:02d}"
            ano, mes = proximo_mes(*ultimo)
    log["candidato"] = f"{ano}{mes:02d}"

    def fim(decisao: str, **extra) -> dict:
        log.update(decisao=decisao, **extra)
        print(json.dumps(log, ensure_ascii=False))
        return log

    # 3. já processado?
    if tem_success(s3, bucket, ano, mes):
        return fim("ja_processado")

    # 4. execução em andamento?
    rodando = ha_execucao_rodando(sfn, state_machine_arn)
    if rodando:
        return fim("execucao_em_andamento", execucao=rodando)

    # 5. a API já publicou o mês?
    if not sonda(ler_chave(secrets), ano, mes):
        return fim("mes_ainda_nao_publicado", codigo_ibge_ref=CODIGO_IBGE_REF)

    if dry_run:
        return fim("dispararia (dry_run)", execucao=nome_execucao(ano, mes))

    # 6. dispara — o name determinístico é a trava de idempotência
    nome = nome_execucao(ano, mes)
    try:
        resp = sfn.start_execution(
            stateMachineArn=state_machine_arn,
            name=nome,
            input=json.dumps({"ano": ano, "mes": mes}),
        )
    except sfn.exceptions.ExecutionAlreadyExists:
        # Já existe execução com esse nome (terminada sem gerar _SUCCESS, ex.: falhou).
        # Não re-disparamos sozinhos para não entrar em loop gastando Glue/API:
        # investigue e rode manualmente com outro name.
        return fim("ja_disparado_antes", execucao=nome)
    return fim("disparado", execucao=nome, execution_arn=resp["executionArn"])


def handler(event, context):
    import boto3  # já vem no runtime da Lambda

    return decidir(
        event,
        s3=boto3.client("s3"),
        sfn=boto3.client("stepfunctions"),
        secrets=boto3.client("secretsmanager"),
        bucket=os.environ["BUCKET"],
        state_machine_arn=os.environ["STATE_MACHINE_ARN"],
    )

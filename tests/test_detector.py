"""
Testes unitários do detector — sem AWS, sem internet.

S3 e Step Functions são substituídos por "dublês" (fakes) em memória.
Rodar:  python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "lambda"))
import handler_detector as d  # noqa: E402

BUCKET = "bucket-teste"
SM_ARN = "arn:aws:states:us-east-1:123456789012:stateMachine:transparencia-ingestao"


class FakeS3:
    """Imita list_objects_v2 (com Delimiter) sobre um conjunto de keys."""

    def __init__(self, keys):
        self.keys = set(keys)

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None, MaxKeys=1000):
        hits = sorted(k for k in self.keys if k.startswith(Prefix))
        if Delimiter:
            prefixes = sorted({Prefix + k[len(Prefix):].split(Delimiter)[0] + Delimiter
                               for k in hits if Delimiter in k[len(Prefix):]})
            return {"CommonPrefixes": [{"Prefix": p} for p in prefixes]}
        return {"Contents": [{"Key": k} for k in hits[:MaxKeys]]}

    def get_paginator(self, _nome):
        s3 = self

        class P:
            def paginate(self, **kw):
                yield s3.list_objects_v2(**kw)

        return P()


class FakeSFN:
    """Imita a regra das state machines Standard: name repetido => erro."""

    class exceptions:
        class ExecutionAlreadyExists(Exception):
            pass

    def __init__(self, rodando=None):
        self.nomes = set()
        self.rodando = rodando
        self.disparos = []

    def list_executions(self, stateMachineArn, statusFilter, maxResults):
        return {"executions": [{"name": self.rodando}] if self.rodando else []}

    def start_execution(self, stateMachineArn, name, input):
        if name in self.nomes:
            raise self.exceptions.ExecutionAlreadyExists(name)
        self.nomes.add(name)
        self.disparos.append((name, input))
        return {"executionArn": f"{SM_ARN}:{name}".replace("stateMachine", "execution")}


class FakeSecrets:
    def get_secret_value(self, SecretId):
        return {"SecretString": '{"chave-api-dados": "fake"}'}


def success(ano, mes):
    return f"raw/bolsa_familia/ano={ano}/mes={mes:02d}/_SUCCESS"


def json_mun(ano, mes):
    return f"raw/bolsa_familia/ano={ano}/mes={mes:02d}/uf=SP/municipio=3550308.json"


def rodar(event, s3, sfn, publicados=("202605",)):
    def sonda(_chave, ano, mes):
        return f"{ano}{mes:02d}" in publicados

    return d.decidir(event, s3, sfn, FakeSecrets(), BUCKET, SM_ARN, sonda=sonda)


class TestLogicaPura(unittest.TestCase):
    def test_proximo_mes_normal(self):
        self.assertEqual(d.proximo_mes(2026, 4), (2026, 5))

    def test_virada_de_ano(self):  # critério de aceite 5
        self.assertEqual(d.proximo_mes(2026, 12), (2027, 1))

    def test_parse_invalido(self):
        for v in ("2026", "202613", "abcdef"):
            with self.assertRaises(ValueError):
                d.parse_aaaamm(v)


class TestDetector(unittest.TestCase):
    def setUp(self):
        # abril fechado; maio só tem JSONs parciais (sem _SUCCESS)
        self.s3 = FakeS3({success(2026, 4), json_mun(2026, 4), json_mun(2026, 5)})

    def test_ultimo_processado_ignora_mes_sem_success(self):
        self.assertEqual(d.ultimo_mes_processado(self.s3, BUCKET), (2026, 4))

    def test_dispara_mes_novo_publicado(self):  # critério 1
        sfn = FakeSFN()
        r = rodar({}, self.s3, sfn)
        self.assertEqual(r["decisao"], "disparado")
        self.assertEqual(sfn.disparos, [("bolsa-familia-202605", '{"ano": 2026, "mes": 5}')])

    def test_idempotente_10_vezes_no_dia(self):  # critério 2
        sfn = FakeSFN()
        decisoes = [rodar({}, self.s3, sfn)["decisao"] for _ in range(10)]
        self.assertEqual(len(sfn.disparos), 1)
        self.assertEqual(decisoes[0], "disparado")
        self.assertTrue(all(x == "ja_disparado_antes" for x in decisoes[1:]))

    def test_nao_dispara_com_execucao_rodando(self):
        sfn = FakeSFN(rodando="bolsa-familia-202605")
        self.assertEqual(rodar({}, self.s3, sfn)["decisao"], "execucao_em_andamento")
        self.assertEqual(sfn.disparos, [])

    def test_mes_ainda_nao_publicado(self):  # critério 3
        sfn = FakeSFN()
        r = rodar({}, self.s3, sfn, publicados=())
        self.assertEqual(r["decisao"], "mes_ainda_nao_publicado")
        self.assertEqual(sfn.disparos, [])

    def test_ja_processado(self):
        sfn = FakeSFN()
        r = rodar({"ano": 2026, "mes": 4}, self.s3, sfn)
        self.assertEqual(r["decisao"], "ja_processado")

    def test_virada_de_ano_pelo_evento(self):  # critério 5, ponta a ponta
        sfn = FakeSFN()
        r = rodar({"ultimo_processado": "202612"}, self.s3, sfn, publicados=())
        self.assertEqual(r["candidato"], "202701")
        self.assertEqual(r["decisao"], "mes_ainda_nao_publicado")

    def test_dry_run_nao_dispara(self):
        sfn = FakeSFN()
        r = rodar({"dry_run": True}, self.s3, sfn)
        self.assertEqual(r["decisao"], "dispararia (dry_run)")
        self.assertEqual(sfn.disparos, [])

    def test_bucket_vazio_usa_mes_inicial(self):
        sfn = FakeSFN()
        r = rodar({"dry_run": True}, FakeS3(set()), sfn, publicados=(d.MES_INICIAL,))
        self.assertEqual(r["origem_candidato"], "MES_INICIAL")
        self.assertEqual(r["candidato"], d.MES_INICIAL)


if __name__ == "__main__":
    unittest.main()

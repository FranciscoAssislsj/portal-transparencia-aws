# Operação — deploy, custos e teardown

Região: `us-east-1`. Placeholders: `<bucket>` (bucket do data lake) e `<conta>` (ID da conta AWS).

Passo a passo pelo console: [guia da mentoria](https://github.com/ckoliveiraa/portal-transparencia-aws/tree/main/modulos)
(itens 1–11) e [`auto-trigger.md`](auto-trigger.md#deploy-pelo-console) (itens 12–15).

> No guia da mentoria, a Lambda worker é criada com o nome `transparencia-ingestao`; aqui ela se
> chama `transparencia-ingestao-worker`. Use o mesmo nome na Lambda, na definição da state machine
> e na policy do Step Functions.

## Inventário de recursos

| # | Recurso | Nome | Configuração |
|---|---------|------|--------------|
| 1 | S3 bucket | `<bucket>` | privado; prefixos `raw/`, `curated/`, `_checkpoints/`, `scripts/`, `athena-results/` |
| 2 | Secrets Manager | `portal-transparencia/chave-api-dados` | string pura ou JSON `{"chave-api-dados": "..."}` |
| 3 | IAM role | `transparencia-ingestao-dim-role` | [`dim-role-policy.json`](../iam/dim-role-policy.json) |
| 4 | Lambda | `transparencia-ingestao-dim` | [`handler_dim.py`](../src/lambda/handler_dim.py) · Py 3.14 · 120 s · 256 MB · Layer `requests` · env `BUCKET` |
| 5 | IAM role | `transparencia-ingestao-worker-role` | [`worker-role-policy.json`](../iam/worker-role-policy.json) |
| 6 | Lambda | `transparencia-ingestao-worker` | [`handler.py`](../src/lambda/handler.py) · Py 3.14 · 15 min · 256 MB · Layer `requests` · env `BUCKET`, `SECRET_NAME` |
| 7 | IAM role | `transparencia-glue-role` | [`glue-role-policy.json`](../iam/glue-role-policy.json) + `AWSGlueServiceRole` |
| 8 | Glue job | `transparencia-glue-bolsa-familia` | [`job_bolsa_familia.py`](../glue/job_bolsa_familia.py) · Glue 5.1 · 2× G.1X · `--BUCKET`, `--enable-glue-datacatalog` |
| 9 | Glue Catalog | database `transparencia` | [`sql/ddl.sql`](../sql/ddl.sql) |
| 10 | IAM role | `transparencia-sfn-role` | [`sfn-role-policy.json`](../iam/sfn-role-policy.json) |
| 11 | Step Functions | `transparencia-ingestao` (Standard) | [`ingestao_bolsa_familia.asl.json`](../stepfunctions/ingestao_bolsa_familia.asl.json) |
| 12 | IAM role | `transparencia-detector-role` | [`detector-role-policy.json`](../iam/detector-role-policy.json) |
| 13 | Lambda | `transparencia-detector-mes` | [`handler_detector.py`](../src/lambda/handler_detector.py) · Py 3.14 · 30 s · 128 MB · sem Layer |
| 14 | IAM role | `transparencia-scheduler-role` | [`scheduler-role-policy.json`](../iam/scheduler-role-policy.json) |
| 15 | EventBridge Scheduler | `transparencia-detector-diario` | `cron(0 9 * * ? *)` · America/Sao_Paulo · payload `{}` |

A ordem da tabela é a ordem de deploy (cada item depende dos anteriores).

**Layer `requests`**

```bash
python -m pip install requests -t layer/python
python -c "import shutil; shutil.make_archive('requests-layer', 'zip', 'layer')"
```

**Carga inicial**: invoque `transparencia-ingestao-dim` com `{}` (popula a dimensão de
municípios). Depois, o primeiro mês pode ser disparado manualmente no Step Functions com
`{"ano": 2026, "mes": 4}`, ou pelo detector (ver [auto-trigger.md](auto-trigger.md)).

## Custos

| Recurso | Modelo de cobrança | Na prática |
|---|---|---|
| Glue job | ~US$ 0,44/DPU-hora, mínimo 1 min, sem Free Tier | centavos por mês processado |
| Secrets Manager | ~US$ 0,40/segredo/mês | fixo |
| S3 | armazenamento + requests | centavos (~MB por mês de dado) |
| Lambda, Step Functions, Scheduler, Athena | por uso | dentro do Free Tier neste volume |

O custo variável só existe quando há mês novo de verdade: o detector garante que o Glue não roda à toa.

## Teardown

A ordem importa. Primeiro remova o que **dispara sozinho**, depois o que **cobra parado**.

1. Scheduler `transparencia-detector-diario`
2. Execuções em andamento no Step Functions (*Stop*), depois a state machine
3. Lambdas: detector, worker e dim
4. Glue job + database `transparencia` (tabelas)
5. Bucket S3 (esvaziar e excluir)
6. Segredo no Secrets Manager (fica 7–30 dias agendado para exclusão, sem cobrança; `--force-delete-without-recovery` apaga na hora)
7. Roles e policies IAM, Layer `requests`
8. Log groups `/aws/lambda/transparencia-*` e `/aws-glue/*` no CloudWatch

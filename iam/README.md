# IAM — roles e policies

Uma role por componente, com **least privilege**. Placeholders: `<bucket>` (bucket do data lake)
e `<conta>` (ID da conta AWS).

| Role | Trust | Policy | Permite |
|------|-------|--------|---------|
| `transparencia-ingestao-dim-role` | [`lambda-trust-policy.json`](lambda-trust-policy.json) | [`dim-role-policy.json`](dim-role-policy.json) | `s3:PutObject` só em `raw/dim_municipios/*` |
| `transparencia-ingestao-worker-role` | [`lambda-trust-policy.json`](lambda-trust-policy.json) | [`worker-role-policy.json`](worker-role-policy.json) | S3 Get/Put + `ListBucket`; ler 1 segredo |
| `transparencia-glue-role` | [`glue-trust-policy.json`](glue-trust-policy.json) | [`glue-role-policy.json`](glue-role-policy.json) + `AWSGlueServiceRole` | ler `raw/`, escrever/apagar `curated*` |
| `transparencia-sfn-role` | [`sfn-trust-policy.json`](sfn-trust-policy.json) | [`sfn-role-policy.json`](sfn-role-policy.json) | invocar o worker; `StartJobRun/GetJobRun/BatchStopJobRun` no job |
| `transparencia-detector-role` | [`lambda-trust-policy.json`](lambda-trust-policy.json) | [`detector-role-policy.json`](detector-role-policy.json) | `ListBucket` em `raw/bolsa_familia/*`; ler 1 segredo; `StartExecution/ListExecutions` em 1 state machine; logs em 1 log group |
| `transparencia-scheduler-role` | [`scheduler-trust-policy.json`](scheduler-trust-policy.json) | [`scheduler-role-policy.json`](scheduler-role-policy.json) | `lambda:InvokeFunction` só no detector |

As Lambdas dim e worker usam também a managed `AWSLambdaBasicExecutionRole` (logs). O detector
**não**: os logs estão na própria policy, restritos ao log group da função, sem `Resource: "*"`.

## Gotchas encontrados

- `s3:ListBucket` é concedido no ARN do **bucket** (sem `/*`). Sem ele, `GetObject` em objeto
  inexistente retorna `AccessDenied` em vez de `NoSuchKey` e quebra a leitura do checkpoint.
- A policy do Glue cobre **`curated*`** (sem `/`) porque o committer do Spark cria um marcador
  `curated_$folder$` na raiz do bucket; com `curated/*`, o job falha com `AccessDenied`.
- `lambda:InvokeFunction` fica na role de quem invoca (Step Functions, Scheduler), nunca na
  role da própria Lambda.
- A trust do Scheduler tem condição `aws:SourceAccount` (proteção contra *confused deputy*).
- O ARN de segredo termina em `-*`: o Secrets Manager acrescenta 6 caracteres aleatórios ao nome.
- O `logs:PutResourcePolicy`/`DescribeLogGroups` da role do Step Functions exige `Resource: "*"`
  (limitação do serviço para log delivery); é o único caso no projeto.

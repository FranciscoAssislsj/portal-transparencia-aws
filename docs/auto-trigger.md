# Gatilho automático de novos meses (detector + scheduler)

## Problema

A API do Portal da Transparência publica cada mês com dias ou semanas de atraso e **não tem
webhook**. O pipeline (`transparencia-ingestao`, Step Functions) era disparado manualmente com
`{"ano": AAAA, "mes": M}`. O objetivo é que ele rode **sozinho** quando um mês novo aparecer,
**sem** reprocessar meses fechados e **sem** disparos duplicados.

## Solução

```mermaid
flowchart LR
    S["EventBridge Scheduler<br/>cron(0 9 * * ? *)<br/>America/Sao_Paulo"] --> D["Lambda<br/>transparencia-detector-mes"]
    D -->|"1. último _SUCCESS"| S3[("S3 raw/")]
    D -->|"2. execução RUNNING?"| SF["Step Functions<br/>transparencia-ingestao"]
    D -->|"3. sonda 1 município"| API["API Portal da<br/>Transparência"]
    D -->|"4. StartExecution<br/>name=bolsa-familia-AAAAMM"| SF
```

A cada invocação o detector:

1. descobre o **último mês processado**: o maior `ano=/mes=` com marcador `_SUCCESS` no S3;
2. calcula o **candidato**: o mês seguinte, com virada de ano (`202612 → 202701`);
3. para se o candidato já tem `_SUCCESS` → `ja_processado`;
4. para se já há execução `RUNNING` → `execucao_em_andamento`;
5. faz **1 GET** na API com um município-sentinela (São Paulo, `codigoIbge=3550308`) e para se
   a resposta vier vazia → `mes_ainda_nao_publicado`;
6. dispara `StartExecution` com **name determinístico** `bolsa-familia-AAAAMM` → `disparado`.

Cada invocação emite **uma linha de log JSON** com o campo `decisao`, o que facilita consultas
no CloudWatch Logs Insights.

## Decisões de design

| Decisão | Motivo |
|---|---|
| **Polling diário** (e não evento) | A fonte não emite eventos; o dado muda no máximo 1×/mês, então 1 sonda/dia custa ~zero. |
| **Estado derivado do `_SUCCESS`** (sem tabela de controle) | O marcador já é escrito pelo worker; uma única fonte de verdade, nada novo para manter consistente. |
| **Idempotência pelo `name` da execução** | Em state machines *Standard*, um `name` repetido gera `ExecutionAlreadyExists`. Mesmo com duas invocações concorrentes, nasce no máximo uma execução por mês. |
| **Não re-disparar mês que falhou** | Uma execução falha "queima" o name e o detector registra `ja_disparado_antes`. Evita loop gastando Glue/API; o reprocessamento é manual e consciente. |
| **Município-sentinela = São Paulo** | Maior município do país: se o mês foi publicado, ele tem registro. |
| **Sem dependências externas** | Só `urllib` (stdlib) + `boto3` do runtime: sem Layer, deploy é colar 1 arquivo. |
| **S3 só via `ListObjectsV2`** | Dispensa `s3:GetObject`; a role tem apenas `s3:ListBucket` restrito ao prefixo `raw/bolsa_familia/*`. |
| **Logs sem `Resource: "*"`** | Em vez da managed `AWSLambdaBasicExecutionRole`, a policy escreve só no log group da função. |
| **Backfill natural** | Faltando vários meses, um é disparado por dia, do mais antigo ao mais novo. |

## Permissões (least privilege)

- [`iam/detector-role-policy.json`](../iam/detector-role-policy.json): `s3:ListBucket` (com
  condição de prefixo), `secretsmanager:GetSecretValue` (1 segredo),
  `states:StartExecution` + `states:ListExecutions` (1 state machine), logs (1 log group).
- [`iam/scheduler-role-policy.json`](../iam/scheduler-role-policy.json): só
  `lambda:InvokeFunction` no detector. A trust policy
  ([`scheduler-trust-policy.json`](../iam/scheduler-trust-policy.json)) restringe a
  `aws:SourceAccount`.

## Configuração da Lambda

| Item | Valor |
|---|---|
| Runtime / handler | Python 3.14 / `handler_detector.handler` |
| Timeout / memória | 30 s / 128 MB |
| `BUCKET` | `<bucket>` |
| `STATE_MACHINE_ARN` | `arn:aws:states:us-east-1:<conta>:stateMachine:transparencia-ingestao` |
| `SECRET_NAME` | `portal-transparencia/chave-api-dados` |
| `CODIGO_IBGE_REF` | `3550308` |

Eventos aceitos (para operação e testes):

| Evento | Efeito |
|---|---|
| `{}` | uso normal (é o payload do Scheduler) |
| `{"ano": 2026, "mes": 5}` | força o candidato |
| `{"ultimo_processado": "202612"}` | simula o último mês processado |
| `{"dry_run": true}` | decide tudo, mas não chama `StartExecution` |

## Deploy pelo console

Pré-requisito: o pipeline base (bucket, segredo, worker, Glue e a state machine
`transparencia-ingestao`) já funcionando.

1. **IAM → Policies → Create policy (JSON):** cole [`iam/detector-role-policy.json`](../iam/detector-role-policy.json)
   trocando `<bucket>` e `<conta>`. Nome: `detector-s3-sfn-secrets`.
2. **IAM → Roles → Create role → AWS service → Lambda:** anexe só `detector-s3-sfn-secrets`
   (sem `AWSLambdaBasicExecutionRole`). Nome: `transparencia-detector-role`.
3. **Lambda → Create function:** nome `transparencia-detector-mes`, Python 3.14, role
   `transparencia-detector-role`. Cole [`handler_detector.py`](../src/lambda/handler_detector.py)
   e ajuste o *handler* para `<arquivo>.handler`. Aplique a configuração da tabela acima.
4. **Teste sem custo:** evento `{"dry_run": true}`. Deve logar `"decisao": "dispararia (dry_run)"`
   ou `"mes_ainda_nao_publicado"`.
5. **IAM → Roles → Create role → Custom trust policy:** cole
   [`iam/scheduler-trust-policy.json`](../iam/scheduler-trust-policy.json) e adicione a inline
   [`iam/scheduler-role-policy.json`](../iam/scheduler-role-policy.json). Nome: `transparencia-scheduler-role`.
6. **EventBridge → Scheduler → Create schedule:** nome `transparencia-detector-diario`, cron
   `0 9 * * ? *`, fuso `America/Sao_Paulo`, *flexible window* Off, alvo **Lambda Invoke** →
   `transparencia-detector-mes` com payload `{}`, role `transparencia-scheduler-role`.

> ⚠️ Ligado, o scheduler dispara o pipeline (e o Glue, que é cobrado) para cada mês novo.
> No teardown, apague-o **primeiro**.

## Validação

Testes unitários: [`tests/test_detector.py`](../tests/test_detector.py), com S3 e Step Functions
simulados em memória. Validação em produção:

| Cenário | Evento | Resultado observado |
|---|---|---|
| Mês novo publicado, sem `_SUCCESS` | `{}` | `disparado` → execução `bolsa-familia-202605` |
| Reinvocação com execução em curso | `{}` (2×) | `execucao_em_andamento`, nenhuma execução nova |
| Mês não publicado | `{"ultimo_processado": "202611"}` | `mes_ainda_nao_publicado` |
| Virada de ano | `{"ultimo_processado": "202612", "dry_run": true}` | candidato `202701` |
| Least privilege | revisão das roles | nenhum `Resource: "*"` |

## Evoluções possíveis

- Notificação via **SNS** quando um mês é detectado ou quando uma execução falha.
- Sondar **2–3 sentinelas** de regiões diferentes (tolerância a publicação parcial).
- Disparar o detector pelo `_SUCCESS` do mês anterior (S3 Event → EventBridge) além do cron.

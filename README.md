# Pipeline serverless de dados públicos na AWS — Novo Bolsa Família

[![tests](https://github.com/FranciscoAssislsj/portal-transparencia-aws/actions/workflows/tests.yml/badge.svg)](https://github.com/FranciscoAssislsj/portal-transparencia-aws/actions/workflows/tests.yml)

Pipeline de dados **ponta a ponta e autônomo** que coleta os repasses do **Novo Bolsa Família**
por município na API do **Portal da Transparência**, enriquece com a dimensão de municípios do
**IBGE**, organiza em um **data lake em camadas no S3** e disponibiliza para análise em **SQL
(Athena)**. Um **detector agendado** percebe quando o governo publica um mês novo e dispara o
pipeline sozinho, uma única vez por mês.

**Stack:** Python 3.14 · AWS Lambda · Step Functions · Glue (PySpark) · S3 · Athena · Glue Data
Catalog · EventBridge Scheduler · Secrets Manager · IAM · CloudWatch

## Arquitetura

![Arquitetura do pipeline na AWS](docs/arquitetura-aws.png)

Detalhes em [`docs/arquitetura.md`](docs/arquitetura.md).

## Destaques de engenharia

- **Ingestão resiliente sob rate limit:** a API exige 1 chamada por município (5.571/mês) e
  limita a 180 req/min. O worker roda em **lotes com checkpoint e time budget**, com **retry e
  backoff** em `429` (respeitando `Retry-After`), e retoma de onde parou.
- **Idempotência em todas as camadas:**
  - o worker pula arquivos já gravados;
  - o Glue sobrescreve só as partições afetadas (`partitionOverwriteMode=dynamic`);
  - o detector usa o **name da execução** (`bolsa-familia-AAAAMM`) como chave de idempotência.
    Rodar N vezes gera no máximo 1 execução por mês.
- **Gatilho orientado a dado, sem webhook:** sonda diária barata (1 request) que só dispara o
  pipeline quando o mês existe na fonte, ainda não foi processado e não há execução em curso
  ([`docs/auto-trigger.md`](docs/auto-trigger.md)).
- **Data lake em camadas:** raw (JSON imutável, reprocessável) → curated (Parquet particionado
  por `ano/mes`). O próprio job registra as partições no catálogo, sem crawler.
- **Least privilege:** uma role por componente, recursos explícitos, condições de prefixo e de
  conta. A role do detector não tem nenhum `Resource: "*"` ([`iam/`](iam/README.md)).
- **Segredos fora do código:** a chave da API fica no Secrets Manager.
- **Testado:** testes unitários do detector com S3 e Step Functions simulados, rodando em CI
  (GitHub Actions).

## Estrutura

```
├── src/
│   ├── lambda/
│   │   ├── handler.py            # worker: ingestão dos fatos em lotes
│   │   ├── handler_dim.py        # dimensão de municípios (IBGE) → S3
│   │   └── handler_detector.py   # detector de mês novo → StartExecution
│   ├── ingestao_api.py           # coletor local (mesma lógica do worker)
│   └── build_dim_municipios.py   # gera a dimensão localmente
├── glue/job_bolsa_familia.py     # PySpark: raw JSON → curated Parquet + ADD PARTITION
├── stepfunctions/                # definição ASL da state machine
├── iam/                          # trust + policies de cada role
├── sql/
│   ├── ddl.sql                   # database e tabelas do Athena
│   └── rankings.sql              # análises: top 15 municípios, per capita
├── tests/test_detector.py        # testes unitários do detector
└── docs/                         # arquitetura, auto-trigger, operação, limites da API
```

## Como executar

**Pré-requisitos:** Python 3.12+, conta AWS (`us-east-1`) e uma chave da API do Portal da
Transparência ([cadastro gratuito](https://portaldatransparencia.gov.br/api-de-dados/cadastrar-email)).

```bash
# testes (sem AWS, sem internet)
python -m unittest discover -s tests -v

# coleta local para explorar a API (cp .env.example .env e preencha a chave)
python -m venv .venv && .venv/Scripts/python -m pip install -r src/lambda/requirements.txt
.venv/Scripts/python src/build_dim_municipios.py
.venv/Scripts/python src/ingestao_api.py --ano 2026 --mes 4 --uf SP --limite 5
```

### Reproduzir na AWS do zero

O passo a passo completo pelo console está no guia da mentoria
([portal-transparencia-aws](https://github.com/ckoliveiraa/portal-transparencia-aws)):

| Etapa | Onde |
|---|---|
| 1. Conta, APIs, S3, Secrets Manager, Lambdas, Glue, Athena e Step Functions | [Módulos 00 a 07](https://github.com/ckoliveiraa/portal-transparencia-aws/tree/main/modulos) |
| 2. Gatilho automático (detector + scheduler) | [`docs/auto-trigger.md`](docs/auto-trigger.md#deploy-pelo-console) |
| 3. Teardown | [Módulo 09](https://github.com/ckoliveiraa/portal-transparencia-aws/tree/main/modulos/09-monitoramento-limpeza) |

Inventário de recursos, custos e ordem de teardown: [`docs/operacao.md`](docs/operacao.md).

> Nomes de recursos e policies deste repositório usam os placeholders `<bucket>` e `<conta>`.

## Documentação

| Documento | Conteúdo |
|---|---|
| [`docs/arquitetura.md`](docs/arquitetura.md) | Camadas, componentes, decisões e trade-offs |
| [`docs/auto-trigger.md`](docs/auto-trigger.md) | Design do gatilho automático (detector + scheduler) |
| [`docs/operacao.md`](docs/operacao.md) | Deploy, custos e teardown |
| [`docs/api-endpoints.md`](docs/api-endpoints.md) · [`docs/api-limites.md`](docs/api-limites.md) | Endpoints e rate limits das APIs |

## Créditos

Desenvolvido durante mentoria em engenharia de dados com
[@ckoliveiraa](https://github.com/ckoliveiraa), a partir da base do projeto
[portal-transparencia-aws](https://github.com/ckoliveiraa/portal-transparencia-aws).
Implementei e operei o pipeline na minha conta AWS. O **gatilho automático de novos meses**
(detector, scheduler, policies de least privilege e testes) é de minha autoria.

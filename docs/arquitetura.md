# Arquitetura

Pipeline de dados serverless na AWS, no padrão de **data lake em camadas (medallion)**.

## Visão geral

```mermaid
flowchart LR
    subgraph Fontes
        IBGE["API IBGE<br/>Localidades"]
        PT["API Portal da<br/>Transparência"]
    end

    subgraph Gatilho
        SCH["EventBridge Scheduler<br/>diário"] --> DET["Lambda detector"]
    end

    subgraph Orquestração["Step Functions — transparencia-ingestao"]
        W["Lambda worker<br/>(lotes + checkpoint)"] --> C{"mês<br/>fechou?"}
        C -- não --> W
        C -- sim --> G["Glue job PySpark<br/>JSON → Parquet<br/>+ ADD PARTITION"]
    end

    IBGE --> DIM["Lambda dim"] --> RAWD[("S3 raw/dim_municipios<br/>CSV")]
    DET -- "StartExecution" --> W
    DET -. sonda .-> PT
    PT --> W
    SM["Secrets Manager"] -.-> W
    SM -.-> DET
    W --> RAW[("S3 raw/bolsa_familia<br/>JSON · ano/mes/uf")]
    RAW --> G
    G --> CUR[("S3 curated/bolsa_familia<br/>Parquet · ano/mes")]
    CUR --> ATH["Athena<br/>(Glue Data Catalog)"]
    RAWD --> ATH
```

## Camadas do data lake

| Camada | Prefixo S3 | Formato | Conteúdo |
|--------|-----------|---------|----------|
| **RAW (bronze)** | `raw/bolsa_familia/ano=/mes=/uf=/` | JSON | Resposta crua da API, 1 arquivo por município/mês, + `_SUCCESS` por mês |
| **RAW (dim)** | `raw/dim_municipios/` | CSV | Dimensão de municípios (IBGE), 5.571 linhas |
| **CURATED (silver)** | `curated/bolsa_familia/ano=/mes=/` | Parquet (snappy) | Dados achatados, tipados e particionados |
| **Controle** | `_checkpoints/AAAAMM.json` | JSON | Offset da ingestão em lotes |

O dado bruto é **imutável e reprocessável**; a camada curated é otimizada para consulta
(colunar + partição por `ano/mes`, o que reduz o volume escaneado pelo Athena).

## Componentes

| Serviço | Papel |
|---------|-------|
| **S3** | Armazenamento do data lake (raw, curated, checkpoints) |
| **Secrets Manager** | Chave da API (nada de credencial em código ou variável de ambiente) |
| **Lambda dim** | 1 chamada à API do IBGE → dimensão de municípios |
| **Lambda worker** | Ingestão dos fatos em lotes, com checkpoint, idempotência e retry em `429` |
| **Step Functions** | Repete o worker até o mês fechar e então roda o Glue (`.sync`) |
| **Glue job (PySpark)** | JSON → Parquet; registra as partições novas no Data Catalog |
| **Athena** | SQL serverless sobre o S3 |
| **EventBridge Scheduler + Lambda detector** | Dispara o pipeline quando a API publica um mês novo ([detalhes](auto-trigger.md)) |
| **IAM** | Uma role por componente, least privilege |
| **CloudWatch** | Logs das Lambdas, do Glue e das execuções |

## Por que a ingestão é em lotes

A API exige **1 chamada por município** (`codigoIbge` obrigatório), ou seja, 5.571 chamadas
por mês. O endpoint é tratado como **API restrita (180 req/min)**, o que torna o rate limit o
gargalo: **paralelizar não ajuda** (só gera `429`). A coleta é sequencial
(~0,34 s/req ≈ 32 min/mês) e não cabe nos 15 min de uma Lambda, por isso:

- cada invocação processa até onde o **time budget** permite e salva um **checkpoint** (offset);
- a próxima invocação **retoma** do offset;
- é **idempotente**: se o JSON do município já existe no S3, ele é pulado;
- ao chegar em 5.571, grava o marcador `_SUCCESS` e retorna `concluido: true`;
- o Step Functions faz o loop (`Choice` em `concluido`) e só então dispara o Glue.

## Decisões e trade-offs

- **Lambda em lotes vs. Fargate/Glue Python Shell**: para ~30 min de I/O, Lambda + checkpoint
  é barato e simples de operar. Para jobs de horas, um container no Fargate seria o encaixe natural.
- **Coleta via API vs. download em massa (CSV)**: a API dá granularidade por município e mês,
  mas custa ~30 min por mês; o arquivo em massa seria instantâneo, porém menos controlável.
- **Catalogação pelo próprio job** (`ADD PARTITION`) em vez de crawler: sem custo extra e sem
  inferência de schema; o schema é definido explicitamente em [`sql/ddl.sql`](../sql/ddl.sql).
- **Polling diário vs. evento**: a fonte não oferece webhook (ver [auto-trigger.md](auto-trigger.md)).
- **Deploy pelo console**: a próxima evolução natural é IaC (Terraform/CDK) + CI/CD de deploy.

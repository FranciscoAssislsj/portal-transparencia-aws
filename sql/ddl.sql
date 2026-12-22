-- =====================================================================
-- Athena / Glue Data Catalog — DDL das tabelas
-- =====================================================================
-- Troque <bucket> pelo nome do bucket do data lake.
-- Rodar uma vez. Depois disso, o Glue job registra cada ano/mes novo
-- sozinho (ALTER TABLE ... ADD PARTITION) — não é preciso MSCK REPAIR.
-- =====================================================================

CREATE DATABASE IF NOT EXISTS transparencia;

-- Fato: Parquet particionado por ano/mes (camada curated)
CREATE EXTERNAL TABLE IF NOT EXISTS transparencia.bolsa_familia (
  id bigint,
  data_referencia date,
  codigo_ibge string,
  municipio string,
  uf_sigla string,
  regiao_nome string,
  programa string,
  valor double,
  qtd_beneficiados bigint
)
PARTITIONED BY (ano int, mes int)
STORED AS PARQUET
LOCATION 's3://<bucket>/curated/bolsa_familia/';

-- Carga inicial: descobre partições ano=/mes= já existentes
MSCK REPAIR TABLE transparencia.bolsa_familia;

-- Dimensão de municípios (IBGE): CSV com cabeçalho (camada raw)
CREATE EXTERNAL TABLE IF NOT EXISTS transparencia.dim_municipios (
  codigo_ibge string,
  municipio string,
  uf_sigla string,
  uf_nome string,
  uf_codigo string,
  regiao_sigla string,
  regiao_nome string,
  mesorregiao string,
  microrregiao string
)
ROW FORMAT SERDE 'org.apache.hadoop.hive.serde2.OpenCSVSerde'
STORED AS TEXTFILE
LOCATION 's3://<bucket>/raw/dim_municipios/'
TBLPROPERTIES ('skip.header.line.count' = '1');

-- ==============================================================================
-- COTACOES ENRIQUECIDAS — destino do pipeline de streaming (Dataflow)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --use_legacy_sql=false < sql/construir_tabelas/silver/16_cotacoes_enriquecidas.sql
-- Origem: pipelines/streaming/cotacoes_streaming.py (Pub/Sub cotacoes-eventos ->
--         API de inferencia -> esta tabela), uma linha por evento classificado.
-- Destino: pdm-ceasa.silver.cotacoes_enriquecidas
-- Idempotente: CREATE TABLE IF NOT EXISTS. Nunca CREATE OR REPLACE: a tabela
-- recebe escrita continua do streaming e substituir apagaria os eventos.
-- O Pub/Sub entrega "pelo menos uma vez": a mesma mensagem pode chegar duas
-- vezes. A deduplicacao por evento_id acontece na leitura (gold), nao aqui.
-- Particao por dia de processamento e cluster por ceasa e classe: as consultas
-- da gold e do app filtram por dia recente e agrupam por CEASA e classe.
-- ==============================================================================

CREATE TABLE IF NOT EXISTS `pdm-ceasa.silver.cotacoes_enriquecidas` (
    -- evento como publicado
    evento_id            STRING    NOT NULL OPTIONS (description = 'id unico do evento (uuid do gerador)'),
    data                 DATE      NOT NULL OPTIONS (description = 'dia da cotacao no evento'),
    data_cotacao_origem  DATE               OPTIONS (description = 'dia da cotacao real usada como base pelo gerador'),
    ceasa                STRING    NOT NULL,
    grupo                STRING,
    produto              STRING    NOT NULL,
    unique_id            STRING    NOT NULL OPTIONS (description = 'CEASA__produto, chave da serie no MLOps'),
    preco_minimo         FLOAT64,
    preco_comum          FLOAT64   NOT NULL OPTIONS (description = 'R$ por kg'),
    preco_maximo         FLOAT64,
    anomalia_injetada    BOOL               OPTIONS (description = 'true quando o gerador distorceu o preco de proposito'),
    gerado_em            TIMESTAMP          OPTIONS (description = 'quando o gerador criou o evento'),
    publicado_em         TIMESTAMP NOT NULL OPTIONS (description = 'publish time do Pub/Sub'),
    -- resultado da API de inferencia
    preco_previsto       FLOAT64            OPTIONS (description = 'yhat do campeao para a serie no dia'),
    desvio_pct           FLOAT64            OPTIONS (description = '(preco_comum - preco_previsto) / preco_previsto * 100'),
    score                FLOAT64            OPTIONS (description = '|desvio_pct| / limiar_pct; > 1 = fora do esperado'),
    classe               STRING    NOT NULL OPTIONS (description = 'ACIMA_DO_ESPERADO | NORMAL | ABAIXO_DO_ESPERADO | SEM_PREVISAO'),
    limiar_pct           FLOAT64,
    modelo               STRING,
    versao_id            STRING,
    previsao_gerada_em   TIMESTAMP,
    classificado_em      TIMESTAMP          OPTIONS (description = 'quando a API classificou'),
    -- controle do pipeline
    processado_em        TIMESTAMP NOT NULL OPTIONS (description = 'quando o Dataflow terminou o evento'),
    latencia_ms          FLOAT64            OPTIONS (description = 'processado_em - publicado_em, em ms (ponta a ponta ate o Dataflow)'),
    latencia_api_ms      FLOAT64            OPTIONS (description = 'tempo da chamada HTTP do lote que conteve o evento')
)
PARTITION BY DATE(processado_em)
CLUSTER BY ceasa, classe
OPTIONS (description = 'Cotacoes do streaming enriquecidas pela API de inferencia (score, classe, predicao)');

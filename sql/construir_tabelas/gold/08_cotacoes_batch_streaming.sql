-- ==============================================================================
-- COTACOES BATCH + STREAMING — view que une as duas rotas de dado
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --use_legacy_sql=false < sql/construir_tabelas/gold/08_cotacoes_batch_streaming.sql
-- Conferencia:
--   bq query --use_legacy_sql=false < sql/consultas/gold/17_cotacoes_batch_streaming_check.sql
-- Origens:
--   streaming: pdm-ceasa.silver.cotacoes_enriquecidas (Pub/Sub -> Dataflow -> API)
--              cada evento ja traz a previsao do campeao (MLOps, batch semanal)
--   batch:     pdm-ceasa.silver.ceasa_unificado (boletins oficiais das 5 CEASAs)
-- Destino: pdm-ceasa.gold.cotacoes_batch_streaming (VIEW)
-- Uma linha por dia, CEASA e produto com evento de streaming, lado a lado com:
--   - o resumo dos eventos do dia (deduplicados por evento_id: o Pub/Sub entrega
--     pelo menos uma vez);
--   - a previsao do campeao usada na classificacao (batch do MLOps);
--   - o boletim oficial mais recente ate aquele dia (batch da ingestao). O
--     boletim do dia so sai a tarde, entao boletim_do_dia diz se a comparacao
--     e com o proprio dia ou com o ultimo boletim publicado.
-- Por que VIEW: o streaming grava continuamente e o boletim chega uma vez por
-- dia; a view reflete os dois na hora, sem job de atualizacao.
-- Idempotente: CREATE OR REPLACE VIEW nao guarda dado.
-- ==============================================================================

CREATE OR REPLACE VIEW `pdm-ceasa.gold.cotacoes_batch_streaming`
OPTIONS (description = 'Eventos de streaming por dia, CEASA e produto, ao lado da previsao do campeao e do boletim oficial (batch)')
AS
WITH eventos AS (
    -- streaming: um registro por evento_id (o primeiro processado)
    SELECT *
    FROM `pdm-ceasa.silver.cotacoes_enriquecidas`
    WHERE TRUE
    QUALIFY ROW_NUMBER() OVER (PARTITION BY evento_id ORDER BY processado_em) = 1
),
streaming AS (
    SELECT
        data,
        ceasa,
        produto,
        unique_id,
        COUNT(*)                                   AS eventos,
        COUNTIF(classe = 'ACIMA_DO_ESPERADO')      AS acima,
        COUNTIF(classe = 'NORMAL')                 AS normal,
        COUNTIF(classe = 'ABAIXO_DO_ESPERADO')     AS abaixo,
        COUNTIF(classe = 'SEM_PREVISAO')           AS sem_previsao,
        ROUND(AVG(preco_comum), 3)                 AS preco_medio_eventos,
        ROUND(MIN(preco_comum), 3)                 AS preco_minimo_eventos,
        ROUND(MAX(preco_comum), 3)                 AS preco_maximo_eventos,
        -- previsao do campeao (batch do MLOps) que a API usou; a ultima do dia
        ROUND(ARRAY_AGG(preco_previsto IGNORE NULLS ORDER BY processado_em DESC LIMIT 1)[SAFE_OFFSET(0)], 3) AS preco_previsto,
        ARRAY_AGG(modelo    IGNORE NULLS ORDER BY processado_em DESC LIMIT 1)[SAFE_OFFSET(0)]               AS modelo,
        ARRAY_AGG(versao_id IGNORE NULLS ORDER BY processado_em DESC LIMIT 1)[SAFE_OFFSET(0)]               AS versao_id,
        MIN(processado_em)                         AS primeiro_evento_em,
        MAX(processado_em)                         AS ultimo_evento_em
    FROM eventos
    GROUP BY data, ceasa, produto, unique_id
),
boletim AS (
    -- batch: boletim oficial mais recente ate o dia do evento, por serie
    SELECT
        s.data,
        s.ceasa,
        s.produto,
        u.data         AS data_boletim,
        u.preco_minimo AS preco_minimo_boletim,
        u.preco_comum  AS preco_comum_boletim,
        u.preco_maximo AS preco_maximo_boletim
    FROM streaming s
    JOIN `pdm-ceasa.silver.ceasa_unificado` u
      ON  u.ceasa = s.ceasa
      AND u.produto_canonico = s.produto
      AND u.data <= s.data
    WHERE TRUE
    QUALIFY ROW_NUMBER() OVER (PARTITION BY s.data, s.ceasa, s.produto ORDER BY u.data DESC) = 1
)
SELECT
    s.data,
    s.ceasa,
    s.produto,
    s.unique_id,
    -- streaming
    s.eventos,
    s.acima,
    s.normal,
    s.abaixo,
    s.sem_previsao,
    s.preco_medio_eventos,
    s.preco_minimo_eventos,
    s.preco_maximo_eventos,
    s.primeiro_evento_em,
    s.ultimo_evento_em,
    -- batch: previsao do MLOps
    s.preco_previsto,
    s.modelo,
    s.versao_id,
    -- batch: boletim oficial
    b.data_boletim,
    b.data_boletim = s.data                    AS boletim_do_dia,
    b.preco_minimo_boletim,
    b.preco_comum_boletim,
    b.preco_maximo_boletim,
    -- comparacoes (%): evento contra boletim e previsao contra boletim
    ROUND(SAFE_DIVIDE(s.preco_medio_eventos - b.preco_comum_boletim, b.preco_comum_boletim) * 100, 2) AS desvio_eventos_vs_boletim_pct,
    ROUND(SAFE_DIVIDE(s.preco_previsto      - b.preco_comum_boletim, b.preco_comum_boletim) * 100, 2) AS desvio_previsto_vs_boletim_pct
FROM streaming s
LEFT JOIN boletim b
  USING (data, ceasa, produto);

-- ==============================================================================
-- CONFERENCIA — gold.cotacoes_batch_streaming
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --use_legacy_sql=false < sql/consultas/gold/17_cotacoes_batch_streaming_check.sql
-- Prova, numa linha so:
--   - nenhum evento perdido nem duplicado: soma de eventos da view = eventos
--     distintos na silver (eventos_view = eventos_silver);
--   - granularidade: uma linha por dia, CEASA e produto (linhas = chaves_distintas);
--   - quantas linhas acharam boletim, e quantas com boletim do proprio dia;
--   - nulos nas colunas de batch e faixa das datas e dos desvios.
-- ==============================================================================

WITH v AS (
    SELECT * FROM `pdm-ceasa.gold.cotacoes_batch_streaming`
)
SELECT
    (SELECT COUNT(DISTINCT evento_id) FROM `pdm-ceasa.silver.cotacoes_enriquecidas`) AS eventos_silver,
    SUM(eventos)                                                  AS eventos_view,
    COUNT(*)                                                      AS linhas,
    COUNT(DISTINCT FORMAT('%t|%s|%s', data, ceasa, produto))      AS chaves_distintas,
    COUNTIF(data_boletim IS NOT NULL)                             AS com_boletim,
    COUNTIF(boletim_do_dia)                                       AS boletim_do_dia,
    COUNTIF(preco_previsto IS NULL)                               AS sem_previsao,
    COUNTIF(data_boletim > data)                                  AS boletim_no_futuro,   -- tem que ser 0
    MIN(data)                                                     AS primeiro_dia,
    MAX(data)                                                     AS ultimo_dia,
    MAX(DATE_DIFF(data, data_boletim, DAY))                       AS maior_atraso_boletim_dias,
    MIN(desvio_eventos_vs_boletim_pct)                            AS desvio_eventos_min,
    MAX(desvio_eventos_vs_boletim_pct)                            AS desvio_eventos_max,
    MIN(desvio_previsto_vs_boletim_pct)                           AS desvio_previsto_min,
    MAX(desvio_previsto_vs_boletim_pct)                           AS desvio_previsto_max
FROM v;

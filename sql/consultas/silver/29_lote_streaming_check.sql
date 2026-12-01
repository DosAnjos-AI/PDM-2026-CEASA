-- ==============================================================================
-- Conferencia de um lote de eventos do streaming, pelos evento_id (somente leitura)
-- Execucao: parametrizada (@ids ARRAY<STRING>); usada pela DAG
-- streaming_ponta_a_ponta (orquestracao/airflow/dags), que publica o lote,
-- espera e confere. Pela CLI:
--   bq query --project_id=pdm-ceasa --use_legacy_sql=false \
--     --parameter='ids:ARRAY<STRING>:["<id1>","<id2>"]' \
--     < sql/consultas/silver/29_lote_streaming_check.sql
-- Devolve SEMPRE uma linha:
--   esperados, enriquecidos (evento_id distintos), rejeitados (achados pelo
--   evento_id dentro do payload), faltando = ainda nao processados;
--   classes, acerto contra o gabarito do gerador (anomalia_injetada) e
--   latencias p50/p95 de ponta a ponta e da chamada a API.
-- Nao faz: nao cria nem substitui nenhuma tabela.
-- ==============================================================================

WITH
esperados AS (
    SELECT DISTINCT id FROM UNNEST(@ids) AS id
),
enriquecidas AS (
    SELECT e.*
    FROM `pdm-ceasa.silver.cotacoes_enriquecidas` AS e
    JOIN esperados ON esperados.id = e.evento_id
    WHERE e.processado_em > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 DAY)
    QUALIFY ROW_NUMBER() OVER (PARTITION BY e.evento_id ORDER BY e.processado_em) = 1
),
rejeitadas AS (
    SELECT DISTINCT JSON_VALUE(r.payload, '$.evento_id') AS evento_id
    FROM `pdm-ceasa.silver.cotacoes_rejeitadas` AS r
    JOIN esperados ON esperados.id = JSON_VALUE(r.payload, '$.evento_id')
    WHERE r.recebido_em > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 DAY)
)
SELECT
    (SELECT COUNT(*) FROM esperados)                                          AS esperados,
    (SELECT COUNT(*) FROM enriquecidas)                                       AS enriquecidos,
    (SELECT COUNT(*) FROM rejeitadas)                                         AS rejeitados,
    (SELECT COUNT(*) FROM esperados)
      - (SELECT COUNT(*) FROM enriquecidas) - (SELECT COUNT(*) FROM rejeitadas) AS faltando,
    (SELECT COUNTIF(classe = 'ACIMA_DO_ESPERADO') FROM enriquecidas)          AS acima,
    (SELECT COUNTIF(classe = 'NORMAL') FROM enriquecidas)                     AS normal,
    (SELECT COUNTIF(classe = 'ABAIXO_DO_ESPERADO') FROM enriquecidas)         AS abaixo,
    (SELECT COUNTIF(classe = 'SEM_PREVISAO') FROM enriquecidas)               AS sem_previsao,
    (SELECT COUNTIF(anomalia_injetada) FROM enriquecidas)                     AS anomalias_injetadas,
    (SELECT COUNTIF(anomalia_injetada AND classe NOT IN ('NORMAL', 'SEM_PREVISAO')) FROM enriquecidas)
                                                                              AS anomalias_detectadas,
    (SELECT ROUND(APPROX_QUANTILES(latencia_ms, 100)[OFFSET(50)] / 1000, 1) FROM enriquecidas) AS latencia_p50_s,
    (SELECT ROUND(APPROX_QUANTILES(latencia_ms, 100)[OFFSET(95)] / 1000, 1) FROM enriquecidas) AS latencia_p95_s,
    (SELECT ROUND(APPROX_QUANTILES(latencia_api_ms, 100)[OFFSET(50)]) FROM enriquecidas)        AS api_p50_ms;

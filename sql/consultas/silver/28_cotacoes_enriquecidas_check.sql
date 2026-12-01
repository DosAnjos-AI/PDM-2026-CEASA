-- ==============================================================================
-- Conferencia do streaming: silver.cotacoes_enriquecidas e rejeitadas
-- (somente leitura)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --project_id=pdm-ceasa --use_legacy_sql=false < sql/consultas/silver/28_cotacoes_enriquecidas_check.sql
-- Conferencia de sql/construir_tabelas/silver/16 e 17 e do pipeline
-- pipelines/streaming. Devolve uma linha por dia de processamento com:
--   - volume, duplicatas (mesmo evento_id) e nulos nos campos da API;
--   - distribuicao das classes;
--   - acerto da API contra o gabarito do gerador (anomalia_injetada):
--     anomalia injetada deveria sair fora do NORMAL, e vice-versa;
--   - latencia ponta a ponta (publish -> gravado pelo Dataflow) p50/p95 e
--     latencia da chamada HTTP p50/p95 (metricas de desempenho);
--   - rejeitados no mesmo dia, por etapa.
-- Nao faz: nao cria nem substitui nenhuma tabela.
-- ==============================================================================

WITH enriquecidas AS (
    SELECT
        DATE(processado_em, 'America/Sao_Paulo')                         AS dia,
        COUNT(*)                                                          AS linhas,
        COUNT(DISTINCT evento_id)                                         AS eventos_unicos,
        COUNTIF(classe != 'SEM_PREVISAO' AND preco_previsto IS NULL)      AS nulos_previsao,
        COUNTIF(classe = 'ACIMA_DO_ESPERADO')                             AS acima,
        COUNTIF(classe = 'NORMAL')                                        AS normal,
        COUNTIF(classe = 'ABAIXO_DO_ESPERADO')                            AS abaixo,
        COUNTIF(classe = 'SEM_PREVISAO')                                  AS sem_previsao,
        -- gabarito do gerador: so conta eventos com previsao e com o campo preenchido
        COUNTIF(classe != 'SEM_PREVISAO' AND anomalia_injetada IS NOT NULL
                AND anomalia_injetada = (classe != 'NORMAL'))             AS acertos_gabarito,
        COUNTIF(classe != 'SEM_PREVISAO' AND anomalia_injetada IS NOT NULL) AS com_gabarito,
        APPROX_QUANTILES(latencia_ms, 100)[OFFSET(50)]                    AS latencia_p50_ms,
        APPROX_QUANTILES(latencia_ms, 100)[OFFSET(95)]                    AS latencia_p95_ms,
        APPROX_QUANTILES(latencia_api_ms, 100)[OFFSET(50)]                AS api_p50_ms,
        APPROX_QUANTILES(latencia_api_ms, 100)[OFFSET(95)]                AS api_p95_ms,
        MIN(processado_em)                                                AS primeiro,
        MAX(processado_em)                                                AS ultimo
    FROM `pdm-ceasa.silver.cotacoes_enriquecidas`
    GROUP BY dia
),
rejeitadas AS (
    SELECT
        DATE(recebido_em, 'America/Sao_Paulo') AS dia,
        COUNT(*)                              AS rejeitados,
        STRING_AGG(DISTINCT CONCAT(etapa, ':', motivo), ', ') AS motivos
    FROM `pdm-ceasa.silver.cotacoes_rejeitadas`
    GROUP BY dia
)
SELECT
    COALESCE(e.dia, r.dia)                                     AS dia,
    e.linhas,
    e.linhas - e.eventos_unicos                                AS duplicatas,
    e.nulos_previsao,
    e.acima, e.normal, e.abaixo, e.sem_previsao,
    ROUND(SAFE_DIVIDE(e.acertos_gabarito, e.com_gabarito) * 100, 1) AS acerto_gabarito_pct,
    ROUND(e.latencia_p50_ms) AS latencia_p50_ms,
    ROUND(e.latencia_p95_ms) AS latencia_p95_ms,
    ROUND(e.api_p50_ms)      AS api_p50_ms,
    ROUND(e.api_p95_ms)      AS api_p95_ms,
    IFNULL(r.rejeitados, 0)  AS rejeitados,
    r.motivos
FROM enriquecidas AS e
FULL OUTER JOIN rejeitadas AS r ON r.dia = e.dia
ORDER BY dia DESC;

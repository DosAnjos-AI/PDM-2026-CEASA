-- ==============================================================================
-- ALERTAS DE PRECO DIARIO — gold sobre as cotacoes enriquecidas do streaming
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --use_legacy_sql=false < sql/construir_tabelas/gold/07_alertas_preco_diario.sql
-- Origem: pdm-ceasa.silver.cotacoes_enriquecidas
-- Destino: pdm-ceasa.gold.alertas_preco_diario (VIEW)
-- Por que VIEW: a silver recebe eventos continuamente; a view reflete o ultimo
-- evento na hora, sem job de atualizacao. O volume e pequeno (eventos do dia).
-- Uma linha por dia, CEASA e produto, com o resumo da classificacao:
--   - deduplica por evento_id (o Pub/Sub entrega pelo menos uma vez);
--   - situacao = ALERTA_ALTA / ALERTA_BAIXA quando a maioria dos eventos do
--     dia saiu fora do esperado naquela direcao, senao NORMAL (ou SEM_PREVISAO).
-- ==============================================================================

CREATE OR REPLACE VIEW `pdm-ceasa.gold.alertas_preco_diario`
OPTIONS (description = 'Resumo diario por CEASA e produto das cotacoes classificadas pela API de inferencia')
AS
WITH eventos AS (
    SELECT *
    FROM `pdm-ceasa.silver.cotacoes_enriquecidas`
    WHERE TRUE
    QUALIFY ROW_NUMBER() OVER (PARTITION BY evento_id ORDER BY processado_em) = 1
),
resumo AS (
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
        ROUND(AVG(preco_comum), 3)                 AS preco_medio,
        ROUND(ANY_VALUE(preco_previsto), 3)        AS preco_previsto,
        ROUND(AVG(desvio_pct), 2)                  AS desvio_medio_pct,
        ROUND(MAX(score), 3)                       AS score_maximo,
        MAX(processado_em)                         AS ultimo_evento_em
    FROM eventos
    GROUP BY data, ceasa, produto, unique_id
)
SELECT
    *,
    CASE
        WHEN sem_previsao = eventos      THEN 'SEM_PREVISAO'
        WHEN acima  * 2 > eventos        THEN 'ALERTA_ALTA'
        WHEN abaixo * 2 > eventos        THEN 'ALERTA_BAIXA'
        ELSE 'NORMAL'
    END AS situacao
FROM resumo;

-- ==============================================================================
-- Frescor e sanidade da silver.ceasa_unificado (somente leitura)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --project_id=pdm-ceasa --use_legacy_sql=false < sql/consultas/silver/26_frescor_unificado_check.sql
-- Usada pela DAG ceasa_ingestao_diaria e pela DAG saude_servicos
-- (orquestracao/airflow/dags). Devolve SEMPRE uma linha; a coluna `ok` resume:
--   - ultima data com cotacao a no maximo `max_dias_sem_dado` dias de hoje
--     (fim de semana e feriado nao tem pregao, por isso a folga);
--   - ultima data sem preco_comum nulo;
--   - preco_comum da ultima semana dentro de uma faixa plausivel (> 0).
-- Nao faz: nao cria nem substitui nenhuma tabela.
-- ==============================================================================

-- --- Variaveis ---
DECLARE max_dias_sem_dado INT64 DEFAULT 5;

WITH
ultima AS (
    SELECT MAX(data) AS data_max FROM `pdm-ceasa.silver.ceasa_unificado`
),
dia AS (
    SELECT
        COUNT(*) AS linhas_ultima_data,
        COUNT(DISTINCT ceasa) AS ceasas_ultima_data,
        COUNTIF(preco_comum IS NULL) AS nulos_preco_comum
    FROM `pdm-ceasa.silver.ceasa_unificado`, ultima
    WHERE data = ultima.data_max
),
semana AS (
    SELECT
        MIN(preco_comum) AS preco_comum_min_7d,
        MAX(preco_comum) AS preco_comum_max_7d
    FROM `pdm-ceasa.silver.ceasa_unificado`, ultima
    WHERE data > DATE_SUB(ultima.data_max, INTERVAL 7 DAY)
)
SELECT
    u.data_max,
    DATE_DIFF(CURRENT_DATE('America/Sao_Paulo'), u.data_max, DAY) AS dias_sem_dado,
    d.linhas_ultima_data,
    d.ceasas_ultima_data,
    d.nulos_preco_comum,
    s.preco_comum_min_7d,
    s.preco_comum_max_7d,
    (
        DATE_DIFF(CURRENT_DATE('America/Sao_Paulo'), u.data_max, DAY) <= max_dias_sem_dado
        AND d.nulos_preco_comum = 0
        AND s.preco_comum_min_7d > 0
    ) AS ok
FROM ultima AS u CROSS JOIN dia AS d CROSS JOIN semana AS s;

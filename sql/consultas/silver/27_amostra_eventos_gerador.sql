-- ==============================================================================
-- Amostra de cotacoes recentes para o gerador de eventos (somente leitura)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --project_id=pdm-ceasa --use_legacy_sql=false < sql/consultas/silver/27_amostra_eventos_gerador.sql
-- Usada pelas DAGs gerador_eventos e streaming_ponta_a_ponta
-- (orquestracao/airflow/dags): cada linha vira uma mensagem no Pub/Sub, que o
-- pipeline de streaming le e envia a API de inferencia. Sorteia
-- `tamanho_amostra` cotacoes dos ultimos `janela_dias` dias da ultima data
-- disponivel, so com preco_comum preenchido.
--
-- data_evento: a data que o evento leva. E o primeiro dia, a partir de hoje
-- (fuso de Sao Paulo), com previsao do campeao para a serie, o mesmo par
-- (unique_id, ds) que a API procura (06_previsoes_api.sql: e_campeao e yhat
-- nao nulo). Nao e sempre hoje: a previsao comeca no dia seguinte ao ultimo
-- dado da serie, entao a CEASA cujo boletim de hoje ja entrou na silver so tem
-- previsao a partir de amanha. Com a data de hoje fixa, esses eventos saiam
-- SEM_PREVISAO (02/12/2026: 45 de 50) e a conferencia de anomalias falhava.
-- Serie sem previsao publicada nao entra na amostra.
-- Nao faz: nao cria nem substitui nenhuma tabela.
-- ==============================================================================

-- --- Variaveis ---
DECLARE tamanho_amostra INT64 DEFAULT 200;  -- teto; a DAG usa as N primeiras (parametro quantidade)
DECLARE janela_dias INT64 DEFAULT 7;  -- preco recente: com 30 dias o preco ja mudou e gera falso alarme
DECLARE fuso STRING DEFAULT 'America/Sao_Paulo';  -- o mesmo da DAG (CEASA_FUSO)

WITH primeira_previsao AS (
    SELECT unique_id, MIN(ds) AS data_evento
    FROM `pdm-ceasa.mlops.previsoes_atuais`
    WHERE IFNULL(e_campeao, TRUE)
      AND yhat IS NOT NULL
      AND ds >= CURRENT_DATE(fuso)
    GROUP BY unique_id
)
SELECT
    c.data,
    p.data_evento,
    c.ceasa,
    c.grupo_canonico,
    c.produto_canonico,
    c.preco_minimo,
    c.preco_comum,
    c.preco_maximo
FROM `pdm-ceasa.silver.ceasa_unificado` AS c
JOIN primeira_previsao AS p
  ON p.unique_id = CONCAT(UPPER(c.ceasa), '__', LOWER(c.produto_canonico))
WHERE c.preco_comum IS NOT NULL
  AND c.data > DATE_SUB(
        (SELECT MAX(data) FROM `pdm-ceasa.silver.ceasa_unificado`),
        INTERVAL janela_dias DAY)
-- LIMIT nao aceita variavel no BigQuery; o sorteio limita pelo QUALIFY
QUALIFY ROW_NUMBER() OVER (ORDER BY RAND()) <= tamanho_amostra;

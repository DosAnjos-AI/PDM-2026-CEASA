-- ==============================================================================
-- Amostra de cotacoes recentes para o gerador de eventos (somente leitura)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --project_id=pdm-ceasa --use_legacy_sql=false < sql/consultas/silver/27_amostra_eventos_gerador.sql
-- Usada pela DAG gerador_eventos (orquestracao/airflow/dags): cada linha vira
-- uma mensagem no Pub/Sub, que o pipeline de streaming le e envia a API de
-- inferencia. Sorteia `tamanho_amostra` cotacoes dos ultimos `janela_dias` dias
-- da ultima data disponivel, so com preco_comum preenchido.
-- Nao faz: nao cria nem substitui nenhuma tabela.
-- ==============================================================================

-- --- Variaveis ---
DECLARE tamanho_amostra INT64 DEFAULT 200;  -- teto; a DAG usa as N primeiras (parametro quantidade)
DECLARE janela_dias INT64 DEFAULT 7;  -- preco recente: com 30 dias o preco ja mudou e gera falso alarme

SELECT
    data,
    ceasa,
    grupo_canonico,
    produto_canonico,
    preco_minimo,
    preco_comum,
    preco_maximo
FROM `pdm-ceasa.silver.ceasa_unificado`
WHERE preco_comum IS NOT NULL
  AND data > DATE_SUB(
        (SELECT MAX(data) FROM `pdm-ceasa.silver.ceasa_unificado`),
        INTERVAL janela_dias DAY)
-- LIMIT nao aceita variavel no BigQuery; o sorteio limita pelo QUALIFY
QUALIFY ROW_NUMBER() OVER (ORDER BY RAND()) <= tamanho_amostra;

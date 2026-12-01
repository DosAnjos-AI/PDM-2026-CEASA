-- ==============================================================================
-- Saude das execucoes de MLOps (somente leitura)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --project_id=pdm-ceasa --use_legacy_sql=false < sql/consultas/metricas/05_execucoes_mlops_check.sql
-- Usada pelas DAGs mlops_treino_semanal e saude_servicos
-- (orquestracao/airflow/dags). Uma linha por tipo de execucao de producao
-- (treino, inferencia), com a ultima execucao, a ultima com sucesso e as
-- falhas dos ultimos 7 dias. Falha e status = 'falhou'; sem_dados_novos e
-- verificacao sao desfechos normais (conferido em 2026-11-30). Execucoes de experimento ficam de fora.
-- Nao faz: nao cria nem substitui nenhuma tabela.
-- ==============================================================================

SELECT
    IFNULL(tipo, 'treino') AS tipo,
    MAX(inicio) AS ultima_execucao,
    MAX(IF(status = 'sucesso', inicio, NULL)) AS ultimo_sucesso,
    TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), MAX(IF(status = 'sucesso', inicio, NULL)), HOUR) AS horas_desde_sucesso,
    COUNTIF(status = 'falhou'
            AND inicio > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)) AS falhas_7d
FROM `pdm-ceasa.mlops.execucoes`
WHERE experimento IS NULL
  AND IFNULL(tipo, 'treino') IN ('treino', 'inferencia')
GROUP BY 1
ORDER BY 1;

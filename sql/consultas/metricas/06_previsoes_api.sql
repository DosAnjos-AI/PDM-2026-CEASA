-- ==============================================================================
-- Previsoes publicadas (campeao e modelos de comparacao), carregadas pela API de
-- inferencia (somente leitura)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --project_id=pdm-ceasa --use_legacy_sql=false < sql/consultas/metricas/06_previsao_campeao_api.sql
-- Usada por servicos/api_inferencia: a API carrega este resultado em memoria e
--   - classifica cada evento comparando o preco dele com o yhat do CAMPEAO
--     (e_campeao) da serie no dia (POST /prever, /prever/lote);
--   - serve as previsoes de todos os modelos publicados (GET /previsao), que o
--     app-precos mostra lado a lado.
-- Uma linha por (unique_id, modelo, ds). unique_id = CEASA__produto (ex.: ES__cenoura).
-- Seleciona colunas explicitas de proposito: as colunas `produto` e `classe`
-- da view previsoes_atuais ainda seguem o formato antigo do unique_id e
-- quebram se forem lidas (achado de 2026-12-01).
-- Nao faz: nao cria nem substitui nenhuma tabela.
-- ==============================================================================

SELECT
    unique_id,
    modelo,
    ds,
    horizonte,
    yhat,
    IFNULL(e_campeao, TRUE) AS e_campeao,
    ultima_semana,
    versao_id,
    run_id,
    gerado_em
FROM `pdm-ceasa.mlops.previsoes_atuais`
WHERE yhat IS NOT NULL
-- garante uma linha por serie, modelo e dia mesmo se a view mudar
QUALIFY ROW_NUMBER() OVER (PARTITION BY unique_id, modelo, ds ORDER BY gerado_em DESC) = 1
ORDER BY unique_id, modelo, ds;

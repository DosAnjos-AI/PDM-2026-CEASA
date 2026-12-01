-- ==============================================================================
-- COTACOES REJEITADAS — dead letter do pipeline de streaming (Dataflow)
-- Execucao (CLI, a partir da raiz do repositorio):
--   bq query --use_legacy_sql=false < sql/construir_tabelas/silver/17_cotacoes_rejeitadas.sql
-- Origem: pipelines/streaming/cotacoes_streaming.py. Todo evento que nao vira
--         linha em silver.cotacoes_enriquecidas cai aqui com o motivo, para
--         nada se perder em silencio:
--           etapa validacao: JSON invalido ou campo obrigatorio ausente/invalido
--           etapa api:       API fora do ar depois das retentativas, ou recusa
--           etapa bigquery:  linha recusada na gravacao
-- Destino: pdm-ceasa.silver.cotacoes_rejeitadas
-- Idempotente: CREATE TABLE IF NOT EXISTS (nunca substitui).
-- ==============================================================================

CREATE TABLE IF NOT EXISTS `pdm-ceasa.silver.cotacoes_rejeitadas` (
    recebido_em  TIMESTAMP NOT NULL OPTIONS (description = 'quando o pipeline rejeitou'),
    etapa        STRING    NOT NULL OPTIONS (description = 'validacao | api | bigquery'),
    motivo       STRING    NOT NULL OPTIONS (description = 'codigo curto do motivo'),
    payload      STRING             OPTIONS (description = 'mensagem original (truncada em 10 mil caracteres)'),
    erro         STRING             OPTIONS (description = 'detalhe do erro')
)
PARTITION BY DATE(recebido_em)
OPTIONS (description = 'Eventos do streaming que nao foram enriquecidos, com o motivo');

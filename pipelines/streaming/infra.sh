#!/usr/bin/env bash
# Infraestrutura do pipeline de streaming. Idempotente: o que já existe é mantido.
#   - API do Dataflow habilitada
#   - tópico cotacoes-eventos e assinatura cotacoes-eventos-dataflow
#   - bucket temporário do Dataflow (objetos apagados após 7 dias)
#   - conta dataflow-streaming com o mínimo: worker do Dataflow, ler a assinatura,
#     escrever SÓ nas duas tabelas do streaming e chamar a API de inferência
#   - tabelas silver.cotacoes_enriquecidas e silver.cotacoes_rejeitadas e a view
#     gold.alertas_preco_diario (SQL em sql/construir_tabelas)
#   - Airflow pode publicar no tópico (já tem pubsub.publisher) e ver jobs do Dataflow
#
# Uso (a partir da raiz do repositório, Linux/macOS ou Git Bash no Windows):
#   bash pipelines/streaming/infra.sh
set -euo pipefail

# --- Configuracao ---
PROJETO="${CEASA_PROJETO:-pdm-ceasa}"
REGIAO="${CEASA_REGIAO:-us-central1}"
TOPICO="cotacoes-eventos"
ASSINATURA="cotacoes-eventos-dataflow"
BUCKET="gs://${PROJETO}-dataflow"
NOME_CONTA="dataflow-streaming"
CONTA="${NOME_CONTA}@${PROJETO}.iam.gserviceaccount.com"
CONTA_AIRFLOW="airflow-orquestrador@${PROJETO}.iam.gserviceaccount.com"
SERVICO_API="api-inferencia"
TABELAS=("silver.cotacoes_enriquecidas" "silver.cotacoes_rejeitadas")
SQLS=(
  sql/construir_tabelas/silver/16_cotacoes_enriquecidas.sql
  sql/construir_tabelas/silver/17_cotacoes_rejeitadas.sql
  sql/construir_tabelas/gold/07_alertas_preco_diario.sql
)

[[ -f pipelines/streaming/cotacoes_streaming.py ]] || { echo "ERRO: rodar a partir da raiz do repositório." >&2; exit 1; }

gcloud services enable dataflow.googleapis.com --project "$PROJETO"

# --- Pub/Sub ---
gcloud pubsub topics describe "$TOPICO" --project "$PROJETO" >/dev/null 2>&1 \
  || gcloud pubsub topics create "$TOPICO" --project "$PROJETO"
gcloud pubsub subscriptions describe "$ASSINATURA" --project "$PROJETO" >/dev/null 2>&1 \
  || gcloud pubsub subscriptions create "$ASSINATURA" --project "$PROJETO" --topic "$TOPICO" \
       --ack-deadline 60 --message-retention-duration 1d --expiration-period never
echo "pubsub ok: $TOPICO -> $ASSINATURA"

# --- Bucket temporario ---
if ! gcloud storage buckets describe "$BUCKET" --project "$PROJETO" >/dev/null 2>&1; then
  gcloud storage buckets create "$BUCKET" --project "$PROJETO" --location "$REGIAO" --uniform-bucket-level-access
  printf '{"rule":[{"action":{"type":"Delete"},"condition":{"age":7}}]}' > /tmp/ciclo_dataflow.json
  gcloud storage buckets update "$BUCKET" --lifecycle-file /tmp/ciclo_dataflow.json
  rm -f /tmp/ciclo_dataflow.json
fi
# Sem soft delete: arquivos temporarios do Dataflow nao precisam de lixeira (custo a toa)
gcloud storage buckets update "$BUCKET" --clear-soft-delete >/dev/null
echo "bucket ok: $BUCKET"

# --- Tabelas (antes das permissoes por tabela) ---
for sql in "${SQLS[@]}"; do
  bq query --project_id "$PROJETO" --use_legacy_sql=false --quiet < "$sql" >/dev/null
  echo "sql ok: $sql"
done

# --- Conta do worker ---
if ! gcloud iam service-accounts describe "$CONTA" --project "$PROJETO" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$NOME_CONTA" --project "$PROJETO" --display-name "Dataflow streaming de cotações"
fi
gcloud projects add-iam-policy-binding "$PROJETO" --member "serviceAccount:$CONTA" \
  --role roles/dataflow.worker --condition None --quiet >/dev/null
gcloud pubsub subscriptions add-iam-policy-binding "$ASSINATURA" --project "$PROJETO" \
  --member "serviceAccount:$CONTA" --role roles/pubsub.subscriber >/dev/null
gcloud pubsub subscriptions add-iam-policy-binding "$ASSINATURA" --project "$PROJETO" \
  --member "serviceAccount:$CONTA" --role roles/pubsub.viewer >/dev/null
gcloud storage buckets add-iam-policy-binding "$BUCKET" \
  --member "serviceAccount:$CONTA" --role roles/storage.objectAdmin >/dev/null
for tabela in "${TABELAS[@]}"; do
  bq add-iam-policy-binding --member "serviceAccount:$CONTA" --role roles/bigquery.dataEditor \
    "${PROJETO}:${tabela}" >/dev/null
done
gcloud run services add-iam-policy-binding "$SERVICO_API" --project "$PROJETO" --region "$REGIAO" \
  --member "serviceAccount:$CONTA" --role roles/run.invoker --quiet >/dev/null
echo "conta ok: $CONTA (dataflow.worker, assinatura, bucket, 2 tabelas, run.invoker na API)"

# --- Airflow: publicar no topico e acompanhar o job ---
gcloud pubsub topics add-iam-policy-binding "$TOPICO" --project "$PROJETO" \
  --member "serviceAccount:$CONTA_AIRFLOW" --role roles/pubsub.publisher >/dev/null
gcloud projects add-iam-policy-binding "$PROJETO" --member "serviceAccount:$CONTA_AIRFLOW" \
  --role roles/dataflow.viewer --condition None --quiet >/dev/null
echo "airflow ok: publica em $TOPICO e lê jobs do Dataflow"

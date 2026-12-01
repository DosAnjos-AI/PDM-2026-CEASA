#!/usr/bin/env bash
# Sobe, para ou mostra o job de streaming no Dataflow.
# Custo: o job ligado custa por hora (1 worker e2-standard-2 + Streaming Engine,
# ~US$ 2-3/dia). Ligar para testar e apresentar; drenar depois.
#
# Uso (a partir da raiz do repositório, com o venv do requirements.txt ativo e
# credencial ADC: gcloud auth application-default login):
#   bash pipelines/streaming/executar.sh iniciar   # sobe o job (leva ~4 min para processar)
#   bash pipelines/streaming/executar.sh status
#   bash pipelines/streaming/executar.sh parar     # drena: termina o que está em voo e para
set -euo pipefail

# --- Configuracao ---
PROJETO="${CEASA_PROJETO:-pdm-ceasa}"
REGIAO="${CEASA_REGIAO:-us-central1}"
JOB="cotacoes-streaming"
BUCKET="gs://${PROJETO}-dataflow"
CONTA="dataflow-streaming@${PROJETO}.iam.gserviceaccount.com"
PYTHON="${PYTHON:-python}"

job_ativo() {
  gcloud dataflow jobs list --project "$PROJETO" --region "$REGIAO" --status active \
    --filter "name=$JOB" --format 'value(id)' 2>/dev/null | head -1
}

case "${1:-}" in
  iniciar)
    if [[ -n "$(job_ativo)" ]]; then
      echo "Job $JOB já está ativo ($(job_ativo)); nada a fazer."; exit 0
    fi
    "$PYTHON" pipelines/streaming/cotacoes_streaming.py \
      --runner DataflowRunner \
      --project "$PROJETO" --region "$REGIAO" --job_name "$JOB" \
      --temp_location "$BUCKET/temp" --staging_location "$BUCKET/staging" \
      --service_account_email "$CONTA" \
      --enable_streaming_engine \
      --machine_type e2-standard-2 --num_workers 1 --max_num_workers 1 \
      --labels origem=pdm-ceasa --labels camada=streaming
    ;;
  parar)
    id="$(job_ativo)"
    [[ -n "$id" ]] || { echo "Nenhum job $JOB ativo."; exit 0; }
    gcloud dataflow jobs drain "$id" --project "$PROJETO" --region "$REGIAO"
    echo "Drenando $id: termina o que está em processamento e para."
    ;;
  status)
    gcloud dataflow jobs list --project "$PROJETO" --region "$REGIAO" --filter "name=$JOB" --limit 5 \
      --format 'table(id,name,state,creationTime)'
    ;;
  *)
    echo "Uso: $0 iniciar|parar|status" >&2; exit 2 ;;
esac

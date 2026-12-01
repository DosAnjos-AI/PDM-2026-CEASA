#!/usr/bin/env bash
# Implanta a API de inferência como Cloud Run Service privado (IAM).
# Idempotente: conta, papéis e serviço existentes são mantidos ou atualizados.
#
# Uso (a partir da raiz do repositório, Linux/macOS ou Git Bash no Windows):
#   bash servicos/api_inferencia/deploy.sh
#
# Teste depois do deploy (token do próprio gcloud):
#   URL=$(gcloud run services describe api-inferencia --region us-central1 --format 'value(status.url)')
#   curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" "$URL/health"
set -euo pipefail

# --- Configuracao ---
PROJETO="${CEASA_PROJETO:-pdm-ceasa}"
REGIAO="${CEASA_REGIAO:-us-central1}"
SERVICO="api-inferencia"
NOME_CONTA="api-inferencia"
CONTA="${NOME_CONTA}@${PROJETO}.iam.gserviceaccount.com"
REPO_IMAGENS="ceasa"
IMAGEM="${REGIAO}-docker.pkg.dev/${PROJETO}/${REPO_IMAGENS}/${SERVICO}:$(git rev-parse --short HEAD)"
LIMIAR_PCT="${CEASA_LIMIAR_PCT:-15}"
# Quem pode chamar a API: Airflow (health check), Dataflow (classificação) e app-precos (previsão)
CHAMADORES=(
  "serviceAccount:airflow-orquestrador@${PROJETO}.iam.gserviceaccount.com"
  "serviceAccount:dataflow-streaming@${PROJETO}.iam.gserviceaccount.com"
  "serviceAccount:app-precos@${PROJETO}.iam.gserviceaccount.com"
)

[[ -f servicos/api_inferencia/Dockerfile ]] || { echo "ERRO: rodar a partir da raiz do repositório." >&2; exit 1; }

# --- Conta de servico: so le o BigQuery ---
if ! gcloud iam service-accounts describe "$CONTA" --project "$PROJETO" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$NOME_CONTA" --project "$PROJETO" --display-name "API de inferência CEASA"
fi
gcloud projects add-iam-policy-binding "$PROJETO" --member "serviceAccount:$CONTA" \
  --role roles/bigquery.jobUser --condition None --quiet >/dev/null
gcloud projects add-iam-policy-binding "$PROJETO" --member "serviceAccount:$CONTA" \
  --role roles/bigquery.dataViewer --condition None --quiet >/dev/null
echo "conta ok: $CONTA (bigquery.jobUser, bigquery.dataViewer)"

# --- Imagem ---
gcloud builds submit . --project "$PROJETO" \
  --config servicos/api_inferencia/cloudbuild.yaml \
  --ignore-file servicos/api_inferencia/.gcloudignore-build \
  --substitutions "_IMAGEM=${IMAGEM}"

# --- Servico privado ---
gcloud run deploy "$SERVICO" --project "$PROJETO" --region "$REGIAO" \
  --image "$IMAGEM" \
  --service-account "$CONTA" \
  --no-allow-unauthenticated \
  --memory 512Mi --cpu 1 --concurrency 80 \
  --min-instances 0 --max-instances 3 \
  --set-env-vars "CEASA_PROJETO=${PROJETO},CEASA_LIMIAR_PCT=${LIMIAR_PCT}" \
  --quiet

for membro in "${CHAMADORES[@]}"; do
  gcloud run services add-iam-policy-binding "$SERVICO" --project "$PROJETO" --region "$REGIAO" \
    --member "$membro" --role roles/run.invoker --quiet >/dev/null
  echo "invoker ok: $membro"
done

gcloud run services describe "$SERVICO" --project "$PROJETO" --region "$REGIAO" \
  --format 'table(metadata.name,status.url,spec.template.spec.serviceAccountName)'

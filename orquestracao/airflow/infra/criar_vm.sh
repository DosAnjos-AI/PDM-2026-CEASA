#!/usr/bin/env bash
# Cria a VM do Airflow e da as permissoes a conta de servico. NAO E EXECUTADO por
# rotina: gera custo (e2-medium, ~US$ 25/mes ligada 24h). Rodar so com aval do grupo.
#
# Idempotente: VM, regra de firewall e papeis ja existentes sao mantidos.
# Uso (a partir da raiz do repositorio, Linux/macOS ou Git Bash no Windows):
#   bash orquestracao/airflow/infra/criar_vm.sh
#
# Depois de criar:
#   gcloud compute ssh airflow-ceasa --zone us-central1-a --tunnel-through-iap -- -L 8080:localhost:8080
#   na VM: git clone <repo> && cd <repo>/orquestracao/airflow && cp .env.exemplo .env
#          docker compose up airflow-init && docker compose up -d
#   painel no notebook: http://localhost:8080 (tunel IAP; a porta nao e exposta)
set -euo pipefail

# --- Configuracao ---
PROJETO="${CEASA_PROJETO:-pdm-ceasa}"
ZONA="${CEASA_ZONA:-us-central1-a}"
VM="${CEASA_VM_AIRFLOW:-airflow-ceasa}"
TIPO_MAQUINA="${CEASA_TIPO_MAQUINA:-e2-medium}"
CONTA_SERVICO="airflow-mlops@${PROJETO}.iam.gserviceaccount.com"
# Minimo para as DAGs: disparar e ler Cloud Run Jobs, consultar BigQuery, publicar no Pub/Sub
PAPEIS=(
  roles/run.developer
  roles/bigquery.jobUser
  roles/bigquery.dataViewer
  roles/pubsub.publisher
  roles/logging.logWriter
)
# Instala Docker com o plugin compose na primeira inicializacao (Debian)
SCRIPT_INICIO='#!/bin/bash
if ! command -v docker >/dev/null; then
  apt-get update && apt-get install -y docker.io docker-compose-plugin git || \
  (curl -fsSL https://get.docker.com | sh && apt-get install -y git)
fi'

# --- Conta de servico ---
gcloud iam service-accounts describe "$CONTA_SERVICO" --project "$PROJETO" >/dev/null \
  || { echo "ERRO: conta de servico $CONTA_SERVICO nao existe." >&2; exit 1; }

for papel in "${PAPEIS[@]}"; do
  gcloud projects add-iam-policy-binding "$PROJETO" \
    --member "serviceAccount:$CONTA_SERVICO" --role "$papel" --condition None --quiet >/dev/null
  echo "papel ok: $papel"
done
# Para o CloudRunExecuteJobOperator disparar o job com a identidade dele
gcloud iam service-accounts add-iam-policy-binding \
  "$(gcloud run jobs describe treino-precos --region us-central1 --project "$PROJETO" --format 'value(spec.template.spec.template.spec.serviceAccountName)')" \
  --member "serviceAccount:$CONTA_SERVICO" --role roles/iam.serviceAccountUser --project "$PROJETO" --quiet >/dev/null \
  || echo "AVISO: conferir roles/iam.serviceAccountUser nas contas dos jobs."

# --- Firewall: SSH so pela faixa do IAP ---
if ! gcloud compute firewall-rules describe permitir-iap-ssh --project "$PROJETO" >/dev/null 2>&1; then
  gcloud compute firewall-rules create permitir-iap-ssh --project "$PROJETO" \
    --direction INGRESS --action allow --rules tcp:22 --source-ranges 35.235.240.0/20
fi

# --- VM ---
if gcloud compute instances describe "$VM" --zone "$ZONA" --project "$PROJETO" >/dev/null 2>&1; then
  echo "VM $VM ja existe; nada a fazer."
else
  gcloud compute instances create "$VM" --project "$PROJETO" --zone "$ZONA" \
    --machine-type "$TIPO_MAQUINA" --image-family debian-12 --image-project debian-cloud \
    --boot-disk-size 30GB --service-account "$CONTA_SERVICO" \
    --scopes https://www.googleapis.com/auth/cloud-platform \
    --metadata startup-script="$SCRIPT_INICIO"
fi

gcloud compute instances describe "$VM" --zone "$ZONA" --project "$PROJETO" \
  --format 'table(name,status,machineType.basename(),serviceAccounts[0].email)'

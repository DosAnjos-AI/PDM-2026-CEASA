#!/usr/bin/env bash
# Pausa ou retoma os gatilhos do Cloud Scheduler que as DAGs do Airflow substituem.
# NAO E EXECUTADO por rotina: mexe em agendamento de jobs de outros membros do grupo.
# Rodar so com o aval do grupo, junto com despausar (ou pausar) as DAGs no Airflow.
#
# Pausar nao apaga: o gatilho fica la, com a mesma agenda, e "retomar" devolve tudo
# como estava. Idempotente: pausar o que ja esta pausado nao faz nada.
#
# Uso (a partir da raiz do repositorio, Linux/macOS ou Git Bash no Windows):
#   bash orquestracao/airflow/infra/alternar_scheduler.sh status
#   bash orquestracao/airflow/infra/alternar_scheduler.sh pausar    # Airflow assume
#   bash orquestracao/airflow/infra/alternar_scheduler.sh retomar   # volta ao Scheduler
set -euo pipefail

# --- Configuracao ---
PROJETO="${CEASA_PROJETO:-pdm-ceasa}"
LOCAL="${CEASA_REGIAO:-us-central1}"
# gatilho do Scheduler -> DAG que o substitui
GATILHOS=(
  "ciclo-ceasa-scheduler-trigger:ceasa_ingestao_diaria"
  "atualizar-prata-ouro-diario-trigger:ceasa_ingestao_diaria"
  "clima-diario-trigger:clima_diario"
  "treino-precos-semanal:mlops_treino_semanal"
)

acao="${1:-}"
case "$acao" in
  status|pausar|retomar) ;;
  *) echo "Uso: $0 status|pausar|retomar" >&2; exit 2 ;;
esac

for par in "${GATILHOS[@]}"; do
  gatilho="${par%%:*}"
  dag="${par##*:}"
  estado="$(gcloud scheduler jobs describe "$gatilho" --location "$LOCAL" --project "$PROJETO" --format 'value(state)')" \
    || { echo "ERRO: gatilho $gatilho nao encontrado." >&2; exit 1; }

  if [[ "$acao" == "pausar" && "$estado" == "ENABLED" ]]; then
    gcloud scheduler jobs pause "$gatilho" --location "$LOCAL" --project "$PROJETO" --quiet
  elif [[ "$acao" == "retomar" && "$estado" == "PAUSED" ]]; then
    gcloud scheduler jobs resume "$gatilho" --location "$LOCAL" --project "$PROJETO" --quiet
  fi
done

# Prova: estado final de cada gatilho, com a DAG correspondente
for par in "${GATILHOS[@]}"; do
  gatilho="${par%%:*}"
  dag="${par##*:}"
  estado="$(gcloud scheduler jobs describe "$gatilho" --location "$LOCAL" --project "$PROJETO" --format 'value(state)')"
  printf '%-40s %-8s substituido por DAG %s\n' "$gatilho" "$estado" "$dag"
done

if [[ "$acao" == "pausar" ]]; then
  echo "Lembrete: despausar agora as DAGs acima no painel do Airflow."
elif [[ "$acao" == "retomar" ]]; then
  echo "Lembrete: pausar agora as DAGs acima no painel do Airflow, ou os jobs rodam duas vezes."
fi

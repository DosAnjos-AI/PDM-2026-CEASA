"""DAG clima_diario: atualiza o clima (Open-Meteo) todo dia às 06:00, como hoje.

Substitui, quando for ativada, o gatilho clima-diario-trigger do Cloud Scheduler
(06:00 todo dia, America/Sao_Paulo). Pausar esse gatilho antes de despausar esta DAG
(infra/alternar_scheduler.sh).

A ida do clima para a silver acontece na prata/ouro da DAG ceasa_ingestao_diaria
(14:00 todo dia), como o plano B das 16:30 faz hoje.
"""
from airflow import DAG
from airflow.operators.python import ShortCircuitOperator
from airflow.providers.google.cloud.operators.cloud_run import CloudRunExecuteJobOperator

from comum import JOB_CLIMA, PADRAO_DAG, PROJETO, REGIAO, no_horario

# --- Configuração ---
TIMEOUT_JOB_S = 30 * 60

with DAG(
    dag_id="clima_diario",
    description="Atualização diária do clima (job clima-diario)",
    schedule="0 6 * * *",
    tags=["ceasa", "ingestao", "batch"],
    **PADRAO_DAG,
) as dag:
    horario = ShortCircuitOperator(task_id="no_horario", python_callable=no_horario)
    clima = CloudRunExecuteJobOperator(
        task_id="atualizar_clima",
        project_id=PROJETO, region=REGIAO, job_name=JOB_CLIMA,
        timeout_seconds=TIMEOUT_JOB_S,
    )

    horario >> clima

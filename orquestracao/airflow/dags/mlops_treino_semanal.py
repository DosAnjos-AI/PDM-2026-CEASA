"""DAG mlops_treino_semanal: treino e promoção do campeão, depois conferência no registro.

Substitui, quando for ativada, o gatilho treino-precos-semanal do Cloud Scheduler
(terça, 17:00). Pausar esse gatilho antes de despausar esta DAG.

O job treino-precos roda por padrão `python -m pipeline.treinar`, que já avalia os
modelos, decide a promoção do campeão e gera as previsões; por isso não há override.
A inferência diária continua no caminho por evento (tópico ceasa-dados-atualizados ->
Workflow inferencia-diaria).
"""
from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.operators.python import PythonOperator, ShortCircuitOperator
from airflow.providers.google.cloud.operators.cloud_run import CloudRunExecuteJobOperator

from comum import JOB_TREINO, PADRAO_DAG, PROJETO, REGIAO, consultar, no_horario

# --- Configuração ---
SQL_EXECUCOES = "consultas/metricas/05_execucoes_mlops_check.sql"
# O treino acabou de rodar: o último sucesso de treino tem de ter menos que isso
MAX_HORAS_DESDE_TREINO = 6


def conferir_registro() -> dict:
    """Prova executada: o job gravou um treino com sucesso em mlops.execucoes agora há pouco."""
    linhas = {l["tipo"]: l for l in consultar(SQL_EXECUCOES)}
    treino = linhas.get("treino")
    if treino is None or treino["horas_desde_sucesso"] is None:
        raise AirflowFailException("Nenhum treino com sucesso em mlops.execucoes.")
    if treino["horas_desde_sucesso"] > MAX_HORAS_DESDE_TREINO:
        raise AirflowFailException(
            f"Job terminou, mas o último treino com sucesso foi há {treino['horas_desde_sucesso']} h: {treino}")
    return {k: str(v) for k, v in treino.items()}


with DAG(
    dag_id="mlops_treino_semanal",
    description="Treino semanal do modelo de preços (champion-challenger) e conferência do registro",
    schedule="0 17 * * 2",
    tags=["ceasa", "mlops", "batch"],
    **PADRAO_DAG,
) as dag:
    horario = ShortCircuitOperator(task_id="no_horario", python_callable=no_horario)
    treinar = CloudRunExecuteJobOperator(
        task_id="treinar_modelos",
        project_id=PROJETO, region=REGIAO, job_name=JOB_TREINO,
        timeout_seconds=3 * 60 * 60,
    )
    conferir = PythonOperator(task_id="conferir_registro_mlops", python_callable=conferir_registro)

    horario >> treinar >> conferir

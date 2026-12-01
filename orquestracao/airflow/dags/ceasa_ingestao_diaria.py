"""DAG ceasa_ingestao_diaria: coleta (dias úteis), prata/ouro e conferência, em ordem.

Roda todo dia às 14:00. Em dia útil coleta as CEASAs; no fim de semana a coleta é
pulada (não há pregão), mas prata/ouro roda igual, porque é ela que leva o clima do
fim de semana (DAG clima_diario, 06:00) para a silver, como o plano B faz hoje.

Substitui, quando for ativada, dois gatilhos do Cloud Scheduler:
  ciclo-ceasa-scheduler-trigger (14:00 seg-sex) e atualizar-prata-ouro-diario-trigger
  (16:30 todo dia). Antes de despausar esta DAG, pausar esses gatilhos
  (infra/alternar_scheduler.sh) para o job não rodar duas vezes.

O caminho por evento (log sink -> Pub/Sub -> Eventarc -> Workflow verificador) continua
existindo: quando a coleta escreve na bronze, o verificador pode atualizar a prata antes
desta DAG. Por isso o job de prata/ouro aqui é o mesmo plano B de hoje, e a DAG termina
conferindo o resultado, não importa quem atualizou.
"""
from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.operators.python import PythonOperator, ShortCircuitOperator
from airflow.providers.google.cloud.operators.cloud_run import CloudRunExecuteJobOperator

from comum import FUSO, JOB_COLETA, JOB_PRATA_OURO, PADRAO_DAG, PROJETO, REGIAO, consultar, no_horario

# --- Configuração ---
SQL_DEFASAGEM = "consultas/silver/25_defasagem_cadeia_check.sql"
SQL_FRESCOR = "consultas/silver/26_frescor_unificado_check.sql"
# Espera máxima por job (o padrão do operador, 600 s, é curto para a coleta)
TIMEOUT_JOB_S = 60 * 60


def e_dia_util(data_interval_end, **_) -> bool:
    """Falso no sábado e no domingo: pula só a coleta, o resto da DAG segue."""
    return data_interval_end.in_timezone(FUSO).weekday() < 5


def registrar_defasagem() -> dict:
    """Mostra no log o que está atrasado na cadeia antes do plano B. Só informativo."""
    linhas = consultar(SQL_DEFASAGEM)
    resumo = next((l for l in linhas if l["regra"] == "resumo"), None)
    if resumo is None:
        raise AirflowFailException("Consulta de defasagem sem linha de resumo: consulta quebrada, não 'em dia'.")
    return {k: resumo[k] for k in ("atrasos_estado", "atrasos_unificado", "atrasos_gold")}


def conferir_frescor() -> dict:
    """Prova executada: a silver.ceasa_unificado tem dado recente, sem nulo e com preço plausível."""
    linhas = consultar(SQL_FRESCOR)
    if len(linhas) != 1:
        raise AirflowFailException(f"Conferência de frescor devolveu {len(linhas)} linhas; esperado 1.")
    linha = linhas[0]
    if not linha["ok"]:
        raise AirflowFailException(f"silver.ceasa_unificado reprovada na conferência: {linha}")
    return {k: str(v) for k, v in linha.items()}


with DAG(
    dag_id="ceasa_ingestao_diaria",
    description="Coleta das CEASAs (dias úteis), atualização prata/ouro e conferência da silver",
    schedule="0 14 * * *",
    tags=["ceasa", "ingestao", "batch"],
    **PADRAO_DAG,
) as dag:
    coleta = CloudRunExecuteJobOperator(
        task_id="coletar_ceasas",
        project_id=PROJETO, region=REGIAO, job_name=JOB_COLETA,
        timeout_seconds=TIMEOUT_JOB_S,
    )
    horario = ShortCircuitOperator(task_id="no_horario", python_callable=no_horario)
    dia_util = ShortCircuitOperator(
        task_id="e_dia_util",
        python_callable=e_dia_util,
        # Pula só a tarefa seguinte (coleta); quem vem depois decide pela trigger_rule
        ignore_downstream_trigger_rules=False,
    )
    defasagem = PythonOperator(
        task_id="registrar_defasagem",
        python_callable=registrar_defasagem,
        trigger_rule="none_failed",
    )
    prata_ouro = CloudRunExecuteJobOperator(
        task_id="atualizar_prata_ouro",
        project_id=PROJETO, region=REGIAO, job_name=JOB_PRATA_OURO,
        timeout_seconds=TIMEOUT_JOB_S,
    )
    frescor = PythonOperator(task_id="conferir_frescor_silver", python_callable=conferir_frescor)

    horario >> dia_util >> coleta >> defasagem >> prata_ouro >> frescor

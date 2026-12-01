"""Configuração e utilitários compartilhados pelas DAGs do projeto CEASA.

Toda configuração vem de variável de ambiente (definida no docker-compose a partir do
arquivo .env), com default igual ao que está implantado no projeto pdm-ceasa.
O SQL nunca fica aqui: as consultas vivem em sql/ na raiz do repositório, montada no
contêiner em SQL_DIR, e são lidas como arquivo.
"""
import logging
import os
from datetime import timedelta
from pathlib import Path

import pendulum

# --- Configuração ---
PROJETO = os.environ.get("CEASA_PROJETO", "pdm-ceasa")
REGIAO = os.environ.get("CEASA_REGIAO", "us-central1")
FUSO = pendulum.timezone(os.environ.get("CEASA_FUSO", "America/Sao_Paulo"))
SQL_DIR = Path(os.environ.get("CEASA_SQL_DIR", "/opt/airflow/sql"))
EMAIL_ALERTA = os.environ.get("CEASA_EMAIL_ALERTA", "")
# Execução agendada que começa com mais atraso que isso é pulada (ver no_horario)
TOLERANCIA_ATRASO = timedelta(hours=int(os.environ.get("CEASA_TOLERANCIA_ATRASO_H", "1")))

# Cloud Run Jobs já implantados (nomes conferidos no GCP em 2026-11-27)
JOB_COLETA = "ciclo-ceasa"
JOB_CLIMA = "clima-diario"
JOB_PRATA_OURO = "atualizar-prata-ouro-diario"
JOB_TREINO = "treino-precos"
JOBS_MONITORADOS = [JOB_COLETA, JOB_CLIMA, JOB_PRATA_OURO, "atualizar-prata-ouro-evento", JOB_TREINO]

# Cloud Run Services checados por HTTP. A API de inferência entra quando existir:
# basta definir CEASA_URL_API_INFERENCIA no .env.
URL_APP_PRECOS = os.environ.get("CEASA_URL_APP_PRECOS", "https://app-precos-nyyrlqc3nq-uc.a.run.app")
URL_API_INFERENCIA = os.environ.get("CEASA_URL_API_INFERENCIA", "")

# Tópico que o pipeline de streaming (Dataflow) vai ler. Ainda não existe no GCP.
TOPICO_EVENTOS = os.environ.get("CEASA_TOPICO_EVENTOS", "cotacoes-eventos")

log = logging.getLogger("ceasa")


def ler_sql(caminho_relativo: str) -> str:
    """Lê um .sql do repositório. Falha ruidosa se o arquivo não estiver montado."""
    arquivo = SQL_DIR / caminho_relativo
    if not arquivo.is_file():
        raise FileNotFoundError(f"SQL não encontrado: {arquivo}. A pasta sql/ do repositório está montada em {SQL_DIR}?")
    return arquivo.read_text(encoding="utf-8")


def consultar(caminho_relativo: str) -> list[dict]:
    """Roda um .sql do repositório no BigQuery e devolve as linhas do último comando.

    Usa o cliente do BigQuery direto (e não um operador) porque as consultas do projeto
    são scripts com DECLARE, e o resultado que interessa é o do SELECT final.
    """
    from google.cloud import bigquery

    cliente = bigquery.Client(project=PROJETO)
    linhas = [dict(linha) for linha in cliente.query(ler_sql(caminho_relativo)).result()]
    log.info("%s devolveu %d linha(s): %s", caminho_relativo, len(linhas), linhas)
    return linhas


def no_horario(dag_run, data_interval_end, **_) -> bool:
    """Trava contra disparo fora de hora. Falso pula a DAG inteira (ShortCircuit).

    Ao despausar uma DAG, ou quando a VM volta depois de ficar fora do ar, o Airflow
    cria na hora a execução do último horário perdido. Sem esta trava, despausar a
    DAG de treino numa quarta retreinaria o modelo pela terça anterior. Execução
    manual sempre passa; agendada só passa se começar até TOLERANCIA_ATRASO depois
    do horário previsto (data_interval_end é o horário em que ela deveria rodar).
    """
    if dag_run.run_type != "scheduled":
        return True
    atraso = pendulum.now("UTC") - data_interval_end
    log.info("Execução agendada para %s, atraso de %s (tolerância %s)", data_interval_end, atraso, TOLERANCIA_ATRASO)
    return atraso <= TOLERANCIA_ATRASO


def avisar_falha(contexto: dict) -> None:
    """Callback de falha: registra no log de forma padronizada.

    O e-mail é enviado pelo próprio Airflow (email_on_failure) quando CEASA_EMAIL_ALERTA
    e o SMTP estão configurados. Slack ou outro canal entram aqui.
    """
    ti = contexto["task_instance"]
    log.error("FALHA na DAG %s, tarefa %s, execução %s. Log: %s",
              ti.dag_id, ti.task_id, contexto.get("run_id"), ti.log_url)


ARGS_PADRAO = {
    "owner": "ceasa",
    "retries": 1,
    "retry_delay": timedelta(minutes=5),
    "email": [EMAIL_ALERTA] if EMAIL_ALERTA else [],
    "email_on_failure": bool(EMAIL_ALERTA),
    "email_on_retry": False,
    "on_failure_callback": avisar_falha,
}

# Toda DAG nasce pausada: nada roda até alguém despausar de propósito.
PADRAO_DAG = {
    "default_args": ARGS_PADRAO,
    "start_date": pendulum.datetime(2026, 11, 1, tz=FUSO),
    "catchup": False,
    "is_paused_upon_creation": True,
    "max_active_runs": 1,
}

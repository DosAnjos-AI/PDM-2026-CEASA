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

# Cloud Run Services checados por HTTP (a API de inferência é privada: vai com token)
URL_APP_PRECOS = os.environ.get("CEASA_URL_APP_PRECOS", "https://app-precos-nyyrlqc3nq-uc.a.run.app")
URL_API_INFERENCIA = os.environ.get("CEASA_URL_API_INFERENCIA", "")

# Streaming: tópico lido pelo Dataflow e nome do job (pipelines/streaming)
TOPICO_EVENTOS = os.environ.get("CEASA_TOPICO_EVENTOS", "cotacoes-eventos")
JOB_DATAFLOW = os.environ.get("CEASA_JOB_DATAFLOW", "cotacoes-streaming")
SQL_AMOSTRA_EVENTOS = "consultas/silver/27_amostra_eventos_gerador.sql"
TIMEOUT_HTTP_S = 30

log = logging.getLogger("ceasa")


def ler_sql(caminho_relativo: str) -> str:
    """Lê um .sql do repositório. Falha ruidosa se o arquivo não estiver montado."""
    arquivo = SQL_DIR / caminho_relativo
    if not arquivo.is_file():
        raise FileNotFoundError(f"SQL não encontrado: {arquivo}. A pasta sql/ do repositório está montada em {SQL_DIR}?")
    return arquivo.read_text(encoding="utf-8")


def consultar(caminho_relativo: str, parametros: list | None = None, registrar: bool = True) -> list[dict]:
    """Roda um .sql do repositório no BigQuery e devolve as linhas do último comando.

    Usa o cliente do BigQuery direto (e não um operador) porque as consultas do projeto
    são scripts com DECLARE, e o resultado que interessa é o do SELECT final.
    `parametros`: lista de bigquery.ScalarQueryParameter/ArrayQueryParameter (@nome no SQL).
    """
    from google.cloud import bigquery

    cliente = bigquery.Client(project=PROJETO)
    config = bigquery.QueryJobConfig(query_parameters=parametros or [])
    linhas = [dict(linha) for linha in cliente.query(ler_sql(caminho_relativo), job_config=config).result()]
    if registrar:
        log.info("%s devolveu %d linha(s): %s", caminho_relativo, len(linhas), linhas)
    return linhas


def token_de_identidade(audiencia: str) -> str:
    """Token OIDC da conta do Airflow para chamar um Cloud Run privado (IAM)."""
    import google.auth.transport.requests
    import google.oauth2.id_token

    return google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), audiencia)


def checar_http(url_base: str, caminho: str, autenticado: bool = False) -> None:
    """Falha se o serviço não responder 200. URL vazia = serviço ainda não implantado.

    autenticado=True envia token de identidade (serviço com --no-allow-unauthenticated).
    """
    import requests
    from airflow.exceptions import AirflowFailException, AirflowSkipException

    if not url_base:
        raise AirflowSkipException("URL não configurada: serviço ainda não implantado.")
    url = url_base.rstrip("/") + caminho
    cabecalhos = {"Authorization": f"Bearer {token_de_identidade(url_base)}"} if autenticado else {}
    try:
        resposta = requests.get(url, headers=cabecalhos, timeout=TIMEOUT_HTTP_S)
    except requests.RequestException as erro:
        raise AirflowFailException(f"{url} não respondeu: {erro}") from erro
    if resposta.status_code != 200:
        raise AirflowFailException(f"{url} respondeu HTTP {resposta.status_code}")
    log.info("%s OK (%.2f s)", url, resposta.elapsed.total_seconds())


def publicar_cotacoes(quantidade: int, fracao_anomalias: float, fator_anomalia: float) -> dict:
    """Publica cotações reais recentes como eventos no tópico do streaming.

    Cada evento parte de uma cotação real da silver, com a data do primeiro dia, a partir
    de hoje, em que o campeão tem previsão para a série (data_evento, calculada no SQL da
    amostra): hoje, ou amanhã para a CEASA cujo boletim de hoje já entrou na silver. Com a
    data de hoje fixa, esses eventos saíam SEM_PREVISAO. Uma fração recebe preço distorcido (multiplicado
    ou dividido por fator_anomalia) e leva anomalia_injetada=true, o gabarito para conferir
    a classificação da API. Devolve os evento_id publicados para quem quiser rastrear.
    """
    import json
    import random
    import uuid
    from datetime import datetime, timezone

    from airflow.providers.google.cloud.hooks.pubsub import PubSubHook

    agora = datetime.now(timezone.utc)
    amostra = consultar(SQL_AMOSTRA_EVENTOS, registrar=False)[:quantidade]
    if not amostra:
        raise ValueError("Amostra vazia: nenhuma cotação recente com previsão do campeão para publicar.")

    mensagens, ids, anomalias = [], [], 0
    for linha in amostra:
        anomalia = random.random() < fracao_anomalias
        multiplicador = (fator_anomalia if random.random() < 0.5 else 1 / fator_anomalia) if anomalia else 1.0
        anomalias += anomalia
        evento = {
            "evento_id": str(uuid.uuid4()),
            "gerado_em": agora.isoformat(),
            "data": linha["data_evento"].isoformat(),
            "data_cotacao_origem": linha["data"].isoformat(),
            "ceasa": linha["ceasa"],
            "grupo": linha["grupo_canonico"],
            "produto": linha["produto_canonico"],
            "preco_minimo": round(float(linha["preco_minimo"]) * multiplicador, 3),
            "preco_comum": round(float(linha["preco_comum"]) * multiplicador, 3),
            "preco_maximo": round(float(linha["preco_maximo"]) * multiplicador, 3),
            "anomalia_injetada": anomalia,
        }
        ids.append(evento["evento_id"])
        mensagens.append({
            "data": json.dumps(evento, ensure_ascii=False).encode("utf-8"),
            "attributes": {"origem": "airflow-gerador", "ceasa": str(linha["ceasa"])},
        })
    PubSubHook().publish(project_id=PROJETO, topic=TOPICO_EVENTOS, messages=mensagens)
    log.info("Publicados %d eventos em %s (%d com anomalia injetada)", len(mensagens), TOPICO_EVENTOS, anomalias)
    return {"publicados": len(mensagens), "anomalias_injetadas": anomalias, "topico": TOPICO_EVENTOS,
            "evento_ids": ids, "publicado_em": agora.isoformat()}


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

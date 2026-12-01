"""DAG saude_servicos: checagem de integridade dos serviços e jobs, a cada 15 minutos.

Só leitura: não dispara nada no GCP. Cada checagem é uma tarefa independente, para o
painel do Airflow mostrar exatamente o que está quebrado. Complementa (não substitui)
os alertas do Cloud Monitoring.

Checagens:
  - Cloud Run Services respondem HTTP 200 (app-precos e, quando existir, a API);
  - a última execução terminada de cada Cloud Run Job não falhou;
  - a silver.ceasa_unificado está fresca (mesma consulta da DAG de ingestão);
  - treino e inferência de MLOps sem falha recente e dentro do prazo.
"""
import requests
from airflow import DAG
from airflow.exceptions import AirflowFailException, AirflowSkipException
from airflow.operators.python import PythonOperator

from comum import (JOBS_MONITORADOS, PADRAO_DAG, PROJETO, REGIAO, URL_API_INFERENCIA,
                   URL_APP_PRECOS, consultar, log)

# --- Configuração ---
TIMEOUT_HTTP_S = 30
# Streamlit expõe este caminho de saúde; a API de inferência deve expor /health
CAMINHO_SAUDE_APP = "/_stcore/health"
CAMINHO_SAUDE_API = "/health"
SQL_FRESCOR = "consultas/silver/26_frescor_unificado_check.sql"
SQL_EXECUCOES = "consultas/metricas/05_execucoes_mlops_check.sql"
# Prazos máximos desde o último sucesso (folga para fim de semana e feriado)
MAX_HORAS_SEM_INFERENCIA = 4 * 24
MAX_HORAS_SEM_TREINO = 8 * 24


def token_de_identidade(audiencia: str) -> str:
    """Token OIDC da conta do Airflow para chamar um Cloud Run privado (IAM)."""
    import google.auth.transport.requests
    import google.oauth2.id_token

    return google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), audiencia)


def checar_http(url_base: str, caminho: str, autenticado: bool = False) -> None:
    """Falha se o serviço não responder 200. URL vazia = serviço ainda não implantado.

    autenticado=True envia token de identidade (serviço com --no-allow-unauthenticated).
    """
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


def checar_jobs() -> dict:
    """Falha se a última execução terminada de algum Cloud Run Job falhou."""
    from google.cloud import run_v2

    cliente = run_v2.ExecutionsClient()
    situacao, com_falha = {}, []
    for job in JOBS_MONITORADOS:
        pai = f"projects/{PROJETO}/locations/{REGIAO}/jobs/{job}"
        terminadas = [e for e in cliente.list_executions(parent=pai) if e.completion_time]
        if not terminadas:
            situacao[job] = "sem execução terminada"
            continue
        ultima = max(terminadas, key=lambda e: e.completion_time)
        falhou = ultima.failed_count > 0 or ultima.succeeded_count == 0
        situacao[job] = f"{'FALHA' if falhou else 'ok'} em {ultima.completion_time.isoformat()}"
        if falhou:
            com_falha.append(job)
    log.info("Situação dos jobs: %s", situacao)
    if com_falha:
        raise AirflowFailException(f"Última execução com falha: {com_falha}. Situação: {situacao}")
    return situacao


def checar_frescor() -> None:
    linha = consultar(SQL_FRESCOR)[0]
    if not linha["ok"]:
        raise AirflowFailException(f"silver.ceasa_unificado desatualizada ou inconsistente: {linha}")


def checar_mlops() -> None:
    linhas = {l["tipo"]: l for l in consultar(SQL_EXECUCOES)}
    problemas = []
    for tipo, prazo in (("inferencia", MAX_HORAS_SEM_INFERENCIA), ("treino", MAX_HORAS_SEM_TREINO)):
        linha = linhas.get(tipo)
        if linha is None or linha["horas_desde_sucesso"] is None:
            problemas.append(f"{tipo}: nenhum sucesso registrado")
            continue
        if linha["horas_desde_sucesso"] > prazo:
            problemas.append(f"{tipo}: último sucesso há {linha['horas_desde_sucesso']} h (prazo {prazo} h)")
        if linha["falhas_7d"] > 0:
            problemas.append(f"{tipo}: {linha['falhas_7d']} falha(s) nos últimos 7 dias")
    if problemas:
        raise AirflowFailException("; ".join(problemas))


with DAG(
    dag_id="saude_servicos",
    description="Health check de Cloud Run Services, Cloud Run Jobs e frescor dos dados",
    schedule="*/15 * * * *",
    tags=["ceasa", "monitoramento"],
    **{**PADRAO_DAG, "default_args": {**PADRAO_DAG["default_args"], "retries": 0}},
) as dag:
    PythonOperator(task_id="http_app_precos", python_callable=checar_http,
                   op_args=[URL_APP_PRECOS, CAMINHO_SAUDE_APP])
    PythonOperator(task_id="http_api_inferencia", python_callable=checar_http,
                   op_args=[URL_API_INFERENCIA, CAMINHO_SAUDE_API], op_kwargs={"autenticado": True})
    PythonOperator(task_id="status_cloud_run_jobs", python_callable=checar_jobs)
    PythonOperator(task_id="frescor_silver", python_callable=checar_frescor)
    PythonOperator(task_id="execucoes_mlops", python_callable=checar_mlops)

"""DAG streaming_ponta_a_ponta: dispara e confere o fluxo de tempo real inteiro.

Disparo manual (demonstração e teste de fumaça), com parâmetros:

  checar_api ─┐
              ├─► publicar_eventos ─► esperar_processamento ─► conferir_resultado
  checar_job ─┘

  1. checar_api: /health da api-inferencia responde 200 (com token de identidade);
  2. checar_job: o job cotacoes-streaming está rodando no Dataflow;
  3. publicar_eventos: publica N cotações do dia no Pub/Sub, parte com anomalia injetada;
  4. esperar_processamento: sensor até todos os evento_id aparecerem no BigQuery
     (enriquecidos ou rejeitados), consultando sql/consultas/silver/29;
  5. conferir_resultado: falha se faltar evento, se houver rejeitado ou se a API não
     detectar a maioria das anomalias; registra classes e latências.

Não sobe o Dataflow: o job é ligado com pipelines/streaming/executar.sh (custo por hora).
Se ele estiver desligado, a DAG para em checar_job com a instrução.
"""
from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.models.param import Param
from airflow.operators.python import PythonOperator
from airflow.sensors.python import PythonSensor

from comum import (JOB_DATAFLOW, PADRAO_DAG, PROJETO, REGIAO, URL_API_INFERENCIA, checar_http, consultar, log,
                   publicar_cotacoes)

# --- Configuração ---
SQL_LOTE = "consultas/silver/29_lote_streaming_check.sql"
ESPERA_MAXIMA_S = 5 * 60
INTERVALO_SENSOR_S = 10
# Fração mínima das anomalias injetadas que a API precisa marcar como fora do NORMAL
MIN_DETECCAO = 0.8


def checar_job() -> None:
    """Consulta a API REST do Dataflow. O DataflowHook do Airflow exige o provider do
    Apache Beam, que a imagem oficial não traz; a API direta só precisa do google-auth."""
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credenciais, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    url = f"https://dataflow.googleapis.com/v1b3/projects/{PROJETO}/locations/{REGIAO}/jobs"
    resposta = AuthorizedSession(credenciais).get(url, params={"filter": "ACTIVE"}, timeout=30)
    resposta.raise_for_status()
    ativos = [j for j in resposta.json().get("jobs", []) if j.get("name") == JOB_DATAFLOW]
    rodando = any(j.get("currentState") == "JOB_STATE_RUNNING" for j in ativos)
    log.info("Jobs ativos com o nome %s: %s", JOB_DATAFLOW, [(j["id"], j.get("currentState")) for j in ativos])
    if not rodando:
        raise AirflowFailException(
            f"Job {JOB_DATAFLOW} não está rodando no Dataflow. Suba com: bash pipelines/streaming/executar.sh iniciar")
    log.info("Job %s rodando no Dataflow", JOB_DATAFLOW)


def publicar(params: dict, ti, **_) -> dict:
    resultado = publicar_cotacoes(params["quantidade"], params["fracao_anomalias"], params["fator_anomalia"])
    ti.xcom_push(key="evento_ids", value=resultado.pop("evento_ids"))
    return resultado


def _resumo_do_lote(ti) -> dict:
    from google.cloud import bigquery

    ids = ti.xcom_pull(task_ids="publicar_eventos", key="evento_ids")
    return consultar(SQL_LOTE, [bigquery.ArrayQueryParameter("ids", "STRING", ids)], registrar=False)[0]


def lote_processado(ti, **_) -> bool:
    r = _resumo_do_lote(ti)
    log.info("Processados %d de %d (%d enriquecidos, %d rejeitados)",
             r["enriquecidos"] + r["rejeitados"], r["esperados"], r["enriquecidos"], r["rejeitados"])
    return r["faltando"] <= 0


def conferir(ti, **_) -> dict:
    r = _resumo_do_lote(ti)
    log.info("Resultado do lote: %s", r)
    problemas = []
    if r["faltando"] > 0:
        problemas.append(f"{r['faltando']} evento(s) não chegaram ao BigQuery")
    if r["rejeitados"] > 0:
        problemas.append(f"{r['rejeitados']} evento(s) rejeitados (ver silver.cotacoes_rejeitadas)")
    if r["anomalias_injetadas"] and r["anomalias_detectadas"] < MIN_DETECCAO * r["anomalias_injetadas"]:
        problemas.append(f"API detectou só {r['anomalias_detectadas']} de {r['anomalias_injetadas']} anomalias")
    if problemas:
        raise AirflowFailException("; ".join(problemas))
    return {k: (float(v) if v is not None and not isinstance(v, int) else v) for k, v in r.items()}


with DAG(
    dag_id="streaming_ponta_a_ponta",
    description="Gera eventos, espera o Dataflow + API processarem e confere o resultado no BigQuery",
    schedule=None,
    tags=["ceasa", "streaming", "verificacao"],
    params={
        "quantidade": Param(50, type="integer", minimum=1, maximum=200, description="eventos a publicar"),
        "fracao_anomalias": Param(0.3, type="number", minimum=0, maximum=1,
                                  description="fração dos eventos com preço distorcido"),
        "fator_anomalia": Param(1.5, type="number", minimum=1.0, maximum=5.0,
                                description="multiplica (ou divide) o preço nas anomalias"),
    },
    **{**PADRAO_DAG, "default_args": {**PADRAO_DAG["default_args"], "retries": 0}},
) as dag:
    api = PythonOperator(task_id="checar_api", python_callable=checar_http,
                         op_args=[URL_API_INFERENCIA, "/health"], op_kwargs={"autenticado": True})
    job = PythonOperator(task_id="checar_job", python_callable=checar_job)
    publicacao = PythonOperator(task_id="publicar_eventos", python_callable=publicar)
    espera = PythonSensor(task_id="esperar_processamento", python_callable=lote_processado,
                          poke_interval=INTERVALO_SENSOR_S, timeout=ESPERA_MAXIMA_S, mode="poke")
    conferencia = PythonOperator(task_id="conferir_resultado", python_callable=conferir)

    [api, job] >> publicacao >> espera >> conferencia

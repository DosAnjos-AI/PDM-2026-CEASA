"""DAG gerador_eventos: publica cotações reais recentes como eventos no Pub/Sub.

É o "gerador de dados" que alimenta o pipeline de streaming: o Dataflow lê o tópico,
chama a API de inferência no Cloud Run e grava o evento enriquecido. Sem agendamento:
roda só quando disparada à mão (demonstração ou carga de teste).

Pré-requisito: o tópico CEASA_TOPICO_EVENTOS existir. A DAG não cria o tópico; a infra
do streaming é de quem implanta o Dataflow, e o formato do payload abaixo é o contrato
a combinar com essa parte.

Payload de cada mensagem (JSON, UTF-8):
  {"evento_id", "gerado_em", "data", "ceasa", "grupo", "produto",
   "preco_minimo", "preco_comum", "preco_maximo"}
"""
import json
import uuid
from datetime import datetime, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator
from airflow.providers.google.cloud.hooks.pubsub import PubSubHook

from comum import PADRAO_DAG, PROJETO, TOPICO_EVENTOS, consultar

# --- Configuração ---
SQL_AMOSTRA = "consultas/silver/27_amostra_eventos_gerador.sql"


def publicar_eventos() -> int:
    """Transforma a amostra da silver em mensagens e publica no tópico.

    Monta e publica na mesma tarefa: a mensagem do Pub/Sub é bytes, que o XCom não
    serializa. Só serialização, sem tratamento de dado.
    """
    agora = datetime.now(timezone.utc).isoformat()
    mensagens = []
    for linha in consultar(SQL_AMOSTRA):
        evento = {
            "evento_id": str(uuid.uuid4()),
            "gerado_em": agora,
            "data": linha["data"].isoformat(),
            "ceasa": linha["ceasa"],
            "grupo": linha["grupo_canonico"],
            "produto": linha["produto_canonico"],
            "preco_minimo": linha["preco_minimo"],
            "preco_comum": linha["preco_comum"],
            "preco_maximo": linha["preco_maximo"],
        }
        mensagens.append({
            "data": json.dumps(evento, ensure_ascii=False, default=float).encode("utf-8"),
            "attributes": {"origem": "airflow-gerador", "ceasa": str(linha["ceasa"])},
        })
    if not mensagens:
        raise ValueError("Amostra vazia: nenhuma cotação recente para publicar.")
    PubSubHook().publish(project_id=PROJETO, topic=TOPICO_EVENTOS, messages=mensagens)
    return len(mensagens)


with DAG(
    dag_id="gerador_eventos",
    description="Publica cotações recentes como eventos no Pub/Sub para o pipeline de streaming",
    schedule=None,
    tags=["ceasa", "streaming", "gerador"],
    **PADRAO_DAG,
) as dag:
    PythonOperator(task_id="publicar_eventos", python_callable=publicar_eventos)

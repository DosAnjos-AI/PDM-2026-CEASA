"""DAG gerador_eventos: publica cotações como eventos no Pub/Sub, simulando o dia de hoje.

É o "gerador de dados" que alimenta o pipeline de streaming: o Dataflow lê o tópico,
chama a API de inferência no Cloud Run e grava o evento enriquecido. Sem agendamento:
roda só quando disparada à mão (demonstração ou carga de teste), com parâmetros.

Cada evento parte de uma cotação real recente da silver, mas com a data de HOJE: a API
compara o preço com a previsão do campeão para o dia, e a previsão só cobre de hoje em
diante. Uma fração dos eventos recebe preço distorcido (anomalia injetada) para a
classificação ACIMA/ABAIXO_DO_ESPERADO aparecer na demonstração; o campo
`anomalia_injetada` permite conferir depois se a API acertou.

Pré-requisito: o tópico CEASA_TOPICO_EVENTOS existir.

Payload de cada mensagem (JSON, UTF-8):
  {"evento_id", "gerado_em", "data", "data_cotacao_origem", "ceasa", "grupo", "produto",
   "preco_minimo", "preco_comum", "preco_maximo", "anomalia_injetada"}
"""
import json
import random
import uuid
from datetime import datetime, timezone

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator
from airflow.providers.google.cloud.hooks.pubsub import PubSubHook

from comum import FUSO, PADRAO_DAG, PROJETO, TOPICO_EVENTOS, consultar, log

# --- Configuração ---
SQL_AMOSTRA = "consultas/silver/27_amostra_eventos_gerador.sql"


def publicar_eventos(params: dict, **_) -> dict:
    """Monta os eventos a partir da amostra da silver e publica no tópico.

    Monta e publica na mesma tarefa: a mensagem do Pub/Sub é bytes, que o XCom não
    serializa. Só serialização e a distorção de preço pedida, sem tratamento de dado.
    """
    quantidade, fracao, fator = params["quantidade"], params["fracao_anomalias"], params["fator_anomalia"]
    agora = datetime.now(timezone.utc)
    hoje = agora.astimezone(FUSO).date().isoformat()
    amostra = consultar(SQL_AMOSTRA)[:quantidade]
    if not amostra:
        raise ValueError("Amostra vazia: nenhuma cotação recente para publicar.")

    mensagens, anomalias = [], 0
    for linha in amostra:
        anomalia = random.random() < fracao
        # Metade das anomalias sobe o preço, metade desce
        multiplicador = (fator if random.random() < 0.5 else 1 / fator) if anomalia else 1.0
        anomalias += anomalia
        evento = {
            "evento_id": str(uuid.uuid4()),
            "gerado_em": agora.isoformat(),
            "data": hoje,
            "data_cotacao_origem": linha["data"].isoformat(),
            "ceasa": linha["ceasa"],
            "grupo": linha["grupo_canonico"],
            "produto": linha["produto_canonico"],
            "preco_minimo": round(float(linha["preco_minimo"]) * multiplicador, 3),
            "preco_comum": round(float(linha["preco_comum"]) * multiplicador, 3),
            "preco_maximo": round(float(linha["preco_maximo"]) * multiplicador, 3),
            "anomalia_injetada": anomalia,
        }
        mensagens.append({
            "data": json.dumps(evento, ensure_ascii=False).encode("utf-8"),
            "attributes": {"origem": "airflow-gerador", "ceasa": str(linha["ceasa"])},
        })
    PubSubHook().publish(project_id=PROJETO, topic=TOPICO_EVENTOS, messages=mensagens)
    log.info("Publicados %d eventos em %s (%d com anomalia injetada)", len(mensagens), TOPICO_EVENTOS, anomalias)
    return {"publicados": len(mensagens), "anomalias_injetadas": anomalias, "topico": TOPICO_EVENTOS}


with DAG(
    dag_id="gerador_eventos",
    description="Publica cotações do dia como eventos no Pub/Sub para o pipeline de streaming",
    schedule=None,
    tags=["ceasa", "streaming", "gerador"],
    params={
        "quantidade": Param(20, type="integer", minimum=1, maximum=200, description="eventos a publicar"),
        "fracao_anomalias": Param(0.3, type="number", minimum=0, maximum=1,
                                  description="fração dos eventos com preço distorcido"),
        "fator_anomalia": Param(1.5, type="number", minimum=1.0, maximum=5.0,
                                description="multiplica (ou divide) o preço nas anomalias"),
    },
    **PADRAO_DAG,
) as dag:
    PythonOperator(task_id="publicar_eventos", python_callable=publicar_eventos)

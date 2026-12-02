"""DAG gerador_eventos: publica cotações como eventos no Pub/Sub, simulando o dia de hoje.

É o "gerador de dados" que alimenta o pipeline de streaming: o Dataflow lê o tópico,
chama a API de inferência no Cloud Run e grava o evento enriquecido. Sem agendamento:
roda só quando disparada à mão (demonstração ou carga de teste), com parâmetros.

Cada evento parte de uma cotação real recente da silver, mas com a data do primeiro dia,
a partir de hoje, em que o campeão tem previsão para a série: a API compara o preço com a
previsão do campeão para aquele dia, e a previsão começa no dia seguinte ao último dado da
série (hoje, ou amanhã para a CEASA que já tem o boletim de hoje). Uma fração dos eventos
recebe preço distorcido (anomalia injetada) para a
classificação ACIMA/ABAIXO_DO_ESPERADO aparecer na demonstração; o campo
`anomalia_injetada` permite conferir depois se a API acertou.

Pré-requisito: o tópico CEASA_TOPICO_EVENTOS existir.

Payload de cada mensagem (JSON, UTF-8):
  {"evento_id", "gerado_em", "data", "data_cotacao_origem", "ceasa", "grupo", "produto",
   "preco_minimo", "preco_comum", "preco_maximo", "anomalia_injetada"}
"""
from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from comum import PADRAO_DAG, publicar_cotacoes


def publicar_eventos(params: dict, **_) -> dict:
    """Publica conforme os parâmetros do disparo (a lógica fica em comum.publicar_cotacoes)."""
    resultado = publicar_cotacoes(params["quantidade"], params["fracao_anomalias"], params["fator_anomalia"])
    resultado.pop("evento_ids")  # não polui o XCom com 200 uuids
    return resultado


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

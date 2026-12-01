"""Regra de classificação: compara o preço do evento com a previsão do campeão.

Função pura, sem I/O, para ser testada isoladamente.
"""
from datetime import datetime, timezone

from app.esquemas import Classe, Evento, Resultado
from app.previsoes import Previsao


def classificar(evento: Evento, previsao: Previsao | None, limiar_pct: float) -> Resultado:
    """Classe pelo desvio percentual: dentro de ±limiar é NORMAL.

    Sem previsão para a série no dia, devolve SEM_PREVISAO em vez de erro: o evento
    segue no pipeline e a ausência fica registrada.
    """
    agora = datetime.now(timezone.utc)
    base = dict(
        evento_id=evento.evento_id,
        unique_id=evento.unique_id,
        preco_comum=evento.preco_comum,
        limiar_pct=limiar_pct,
        classificado_em=agora,
    )
    if previsao is None or previsao.yhat <= 0:
        return Resultado(**base, preco_previsto=None, desvio_pct=None, score=None,
                         classe=Classe.SEM_PREVISAO, modelo=None, versao_id=None, previsao_gerada_em=None)

    desvio = (evento.preco_comum - previsao.yhat) / previsao.yhat * 100
    if desvio > limiar_pct:
        classe = Classe.ACIMA
    elif desvio < -limiar_pct:
        classe = Classe.ABAIXO
    else:
        classe = Classe.NORMAL
    return Resultado(
        **base,
        preco_previsto=round(previsao.yhat, 4),
        desvio_pct=round(desvio, 2),
        score=round(abs(desvio) / limiar_pct, 3),
        classe=classe,
        modelo=previsao.modelo,
        versao_id=previsao.versao_id,
        previsao_gerada_em=previsao.gerado_em,
    )

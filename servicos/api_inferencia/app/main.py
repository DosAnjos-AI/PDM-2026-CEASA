"""API REST de inferência de preços CEASA (Cloud Run Service).

Recebe cotações do pipeline de streaming (Dataflow) e devolve, para cada uma, a previsão
do modelo campeão para a mesma série e dia, o desvio percentual, um score e a classe
(ACIMA_DO_ESPERADO, NORMAL, ABAIXO_DO_ESPERADO ou SEM_PREVISAO).

Endpoints:
  GET  /health        saúde e estado do cache (200 pronto, 503 sem previsão carregada)
  POST /prever        classifica um evento
  POST /prever/lote   classifica vários eventos numa chamada (o Dataflow usa este)
  GET  /previsao      previsão de preço por série e período (o app-precos usa este)
  GET  /series        séries com previsão disponível

Autenticação: feita pelo Cloud Run (IAM, --no-allow-unauthenticated); o código não trata.
"""
import logging
import time
from contextlib import asynccontextmanager
from datetime import date
from functools import partial
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response

from app import config
from app.classificacao import classificar
from app.esquemas import Evento, Lote, PontoPrevisao, RespostaPrevisao, Resultado, ResultadoLote, Serie
from app.previsoes import CachePrevisoes, carregar_do_bigquery

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("api_inferencia")


def criar_app(cache: CachePrevisoes | None = None) -> FastAPI:
    """Fábrica da aplicação. Os testes injetam um cache com carregador falso."""
    cache = cache or CachePrevisoes(
        partial(carregar_do_bigquery, config.PROJETO, config.SQL_PREVISAO), config.TTL_CACHE_S)

    @asynccontextmanager
    async def ciclo_de_vida(_: FastAPI):
        # Carga na partida: a primeira requisição já encontra o cache pronto
        cache.recarregar()
        yield

    app = FastAPI(title="API de inferência - preços CEASA", version="1.0.0", lifespan=ciclo_de_vida)
    app.state.cache = cache

    @app.middleware("http")
    async def medir_tempo(request: Request, call_next):
        """Tempo de processamento no cabeçalho Server-Timing (métrica de desempenho)."""
        inicio = time.perf_counter()
        resposta = await call_next(request)
        ms = (time.perf_counter() - inicio) * 1000
        resposta.headers["Server-Timing"] = f"app;dur={ms:.2f}"
        return resposta

    def exigir_cache() -> None:
        cache.garantir_atual()
        if not cache.pronto:
            raise HTTPException(status_code=503, detail="previsões indisponíveis: " + str(cache.ultimo_erro))

    @app.get("/health")
    def health(response: Response) -> dict:
        cache.garantir_atual()
        estado = cache.estado()
        if not cache.pronto:
            response.status_code = 503
            return {"status": "indisponivel", **estado}
        return {"status": "ok", "limiar_pct": config.LIMIAR_PCT, **estado}

    @app.post("/prever", response_model=Resultado)
    def prever(evento: Evento) -> Resultado:
        exigir_cache()
        return classificar(evento, cache.buscar(evento.unique_id, evento.data), config.LIMIAR_PCT)

    @app.post("/prever/lote", response_model=ResultadoLote)
    def prever_lote(lote: Lote) -> ResultadoLote:
        if len(lote.eventos) > config.MAX_LOTE:
            raise HTTPException(status_code=413, detail=f"lote com {len(lote.eventos)} eventos; máximo {config.MAX_LOTE}")
        exigir_cache()
        resultados = [classificar(e, cache.buscar(e.unique_id, e.data), config.LIMIAR_PCT) for e in lote.eventos]
        contagem = {}
        for r in resultados:
            contagem[r.classe.value] = contagem.get(r.classe.value, 0) + 1
        log.info("Lote classificado: %d eventos %s", len(resultados), contagem)
        return ResultadoLote(resultados=resultados)

    @app.get("/previsao", response_model=RespostaPrevisao)
    def previsao(
        ceasa: str | None = Query(None, min_length=2, max_length=2, description="UF da CEASA, ex.: GO"),
        produto: str | None = Query(None, description="produto canônico, ex.: tomate"),
        inicio: date | None = Query(None, description="primeiro dia (padrão: todos os publicados)"),
        fim: date | None = Query(None, description="último dia"),
        modelos: Literal["campeao", "todos"] = Query("campeao", description="só o campeão ou também os de comparação"),
    ) -> RespostaPrevisao:
        """Previsão de preço. Sem ceasa e produto, devolve todas as séries."""
        exigir_cache()
        if (ceasa is None) != (produto is None):
            raise HTTPException(status_code=422, detail="informe ceasa e produto juntos (ou nenhum dos dois)")
        if inicio and fim and inicio > fim:
            raise HTTPException(status_code=422, detail="inicio depois de fim")
        uid = f"{ceasa.strip().upper()}__{produto.strip().lower()}" if ceasa else None
        if uid and uid not in cache.series():
            raise HTTPException(status_code=404, detail=f"série sem previsão: {uid}")
        pontos = cache.filtrar(uid, inicio, fim, so_campeao=(modelos == "campeao"))
        ref = pontos[0] if pontos else None
        return RespostaPrevisao(
            series=len({p.unique_id for p in pontos}), linhas=len(pontos),
            run_id=ref.run_id if ref else None, versao_id=ref.versao_id if ref else None,
            gerado_em=max((p.gerado_em for p in pontos), default=None),
            previsoes=[PontoPrevisao(unique_id=p.unique_id, ceasa=p.unique_id.split("__", 1)[0],
                                     produto=p.unique_id.split("__", 1)[1], modelo=p.modelo, e_campeao=p.e_campeao,
                                     ds=p.ds, horizonte=p.horizonte, yhat=round(p.yhat, 4),
                                     ultima_semana=p.ultima_semana) for p in pontos],
        )

    @app.get("/series", response_model=list[Serie])
    def series() -> list[Serie]:
        exigir_cache()
        return [Serie(unique_id=uid, ceasa=uid.split("__", 1)[0], produto=uid.split("__", 1)[1],
                      modelo_campeao=ps[0].modelo, ds_min=min(p.ds for p in ps), ds_max=max(p.ds for p in ps))
                for uid, ps in sorted(cache.series().items())]

    return app


app = criar_app()

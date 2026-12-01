"""API REST de inferência de preços CEASA (Cloud Run Service).

Recebe cotações do pipeline de streaming (Dataflow) e devolve, para cada uma, a previsão
do modelo campeão para a mesma série e dia, o desvio percentual, um score e a classe
(ACIMA_DO_ESPERADO, NORMAL, ABAIXO_DO_ESPERADO ou SEM_PREVISAO).

Endpoints:
  GET  /health        saúde e estado do cache (200 pronto, 503 sem previsão carregada)
  POST /prever        um evento
  POST /prever/lote   vários eventos numa chamada (o Dataflow usa este, por eficiência)

Autenticação: feita pelo Cloud Run (IAM, --no-allow-unauthenticated); o código não trata.
"""
import logging
import time
from contextlib import asynccontextmanager
from functools import partial

from fastapi import FastAPI, HTTPException, Request, Response

from app import config
from app.classificacao import classificar
from app.esquemas import Evento, Lote, Resultado, ResultadoLote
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

    return app


app = criar_app()

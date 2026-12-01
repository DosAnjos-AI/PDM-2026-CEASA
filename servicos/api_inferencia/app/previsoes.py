"""Cache em memória da previsão do campeão, recarregado do BigQuery por TTL.

A previsão muda uma vez por dia (job treino-precos), então consultar o BigQuery a cada
evento seria lento e caro. A API carrega tudo (cerca de 1.700 linhas) e responde da
memória em microssegundos.

Falha ao recarregar não derruba a API: mantém a última carga boa e registra o erro. Sem
nenhuma carga boa, a API se declara indisponível (/health 503).
"""
import logging
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Iterable

log = logging.getLogger("api_inferencia.previsoes")


@dataclass(frozen=True)
class Previsao:
    unique_id: str
    ds: date
    yhat: float
    modelo: str
    versao_id: str
    gerado_em: datetime


def carregar_do_bigquery(projeto: str, sql: Path) -> list[Previsao]:
    """Roda o .sql do repositório e devolve as previsões."""
    from google.cloud import bigquery

    cliente = bigquery.Client(project=projeto)
    linhas = cliente.query(sql.read_text(encoding="utf-8")).result()
    return [Previsao(l["unique_id"], l["ds"], float(l["yhat"]), l["modelo"], l["versao_id"], l["gerado_em"])
            for l in linhas]


class CachePrevisoes:
    def __init__(self, carregador: Callable[[], Iterable[Previsao]], ttl_s: int):
        self._carregador = carregador
        self._ttl_s = ttl_s
        self._trava = threading.Lock()
        self._dados: dict[tuple[str, date], Previsao] = {}
        self._carregado_em: float | None = None
        self.ultimo_erro: str | None = None

    def recarregar(self) -> None:
        """Substitui o cache inteiro de uma vez; em erro, mantém o anterior."""
        inicio = time.monotonic()
        try:
            novos = {(p.unique_id, p.ds): p for p in self._carregador()}
        except Exception as erro:  # noqa: BLE001 - qualquer falha do BigQuery mantém o cache antigo
            self.ultimo_erro = repr(erro)[:500]
            log.exception("Falha ao recarregar previsões; mantendo %d linhas em cache", len(self._dados))
            return
        if not novos:
            self.ultimo_erro = "consulta de previsão voltou vazia"
            log.error("Consulta de previsão voltou vazia; mantendo %d linhas em cache", len(self._dados))
            return
        self._dados = novos
        self._carregado_em = time.time()
        self.ultimo_erro = None
        log.info("Previsões carregadas: %d linhas, %d séries em %.2f s",
                 len(novos), len({k[0] for k in novos}), time.monotonic() - inicio)

    def _vencido(self) -> bool:
        return self._carregado_em is None or time.time() - self._carregado_em > self._ttl_s

    def garantir_atual(self) -> None:
        """Recarrega se o TTL venceu. Só uma thread recarrega; as outras usam o cache atual."""
        if self._vencido() and self._trava.acquire(blocking=False):
            try:
                if self._vencido():
                    self.recarregar()
            finally:
                self._trava.release()

    def buscar(self, unique_id: str, ds: date) -> Previsao | None:
        return self._dados.get((unique_id, ds))

    @property
    def pronto(self) -> bool:
        return bool(self._dados)

    def estado(self) -> dict:
        gerados = {p.gerado_em for p in self._dados.values()}
        datas = [k[1] for k in self._dados]
        return {
            "linhas": len(self._dados),
            "series": len({k[0] for k in self._dados}),
            "ds_min": min(datas).isoformat() if datas else None,
            "ds_max": max(datas).isoformat() if datas else None,
            "previsao_gerada_em": max(gerados).isoformat() if gerados else None,
            "carregado_em": datetime.fromtimestamp(self._carregado_em).isoformat() if self._carregado_em else None,
            "ultimo_erro": self.ultimo_erro,
        }

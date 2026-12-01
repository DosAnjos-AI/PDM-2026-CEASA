"""Pipeline de streaming (Apache Beam / Dataflow): Pub/Sub -> API de inferência -> BigQuery.

Fluxo por evento:
  1. lê a mensagem da assinatura do Pub/Sub (o timestamp do elemento é o publish time);
  2. valida o JSON e os campos obrigatórios; inválido vai para a dead letter;
  3. agrupa em janelas fixas e em lotes (GroupIntoBatches), para fazer uma chamada HTTP
     por lote em vez de uma por evento;
  4. chama POST /prever/lote na API do Cloud Run (privada: token de identidade da conta
     do worker), com timeout e retentativa com espera exponencial;
  5. anexa ao evento a predição, o desvio, o score e a classe devolvidos pela API;
  6. grava em silver.cotacoes_enriquecidas; o que falhar em qualquer etapa vai para
     silver.cotacoes_rejeitadas com o motivo (nada se perde em silêncio).

Execução local (DirectRunner) e no Dataflow: ver README.md desta pasta.
"""
import argparse
import json
import logging
import random
import time
from datetime import date, datetime, timezone

import apache_beam as beam
from apache_beam import window
from apache_beam.metrics import Metrics
from apache_beam.options.pipeline_options import PipelineOptions, SetupOptions, StandardOptions
from apache_beam.transforms.util import GroupIntoBatches

# --- Configuração (defaults; todos podem ser trocados por argumento) ---
PROJETO = "pdm-ceasa"
ASSINATURA = f"projects/{PROJETO}/subscriptions/cotacoes-eventos-dataflow"
URL_API = "https://api-inferencia-nyyrlqc3nq-uc.a.run.app"
TABELA_ENRIQUECIDAS = f"{PROJETO}:silver.cotacoes_enriquecidas"
TABELA_REJEITADAS = f"{PROJETO}:silver.cotacoes_rejeitadas"
JANELA_S = 10            # janela fixa de agrupamento
TAMANHO_LOTE = 100       # eventos por chamada à API (a API aceita até 500)
ESPERA_LOTE_S = 5        # tempo máximo segurando um lote incompleto
TIMEOUT_API_S = 10
TENTATIVAS_API = 4
RENOVAR_TOKEN_S = 45 * 60  # token de identidade vale 1 h

REJEITADOS = "rejeitados"
CAMPOS_API = ("evento_id", "data", "ceasa", "produto", "preco_comum")
LIMITE_PAYLOAD = 10_000

log = logging.getLogger("cotacoes_streaming")


def agora() -> datetime:
    return datetime.now(timezone.utc)


def rejeicao(etapa: str, motivo: str, payload: str, erro: str | None = None) -> dict:
    """Linha da dead letter (silver.cotacoes_rejeitadas)."""
    return {"recebido_em": agora().isoformat(), "etapa": etapa, "motivo": motivo,
            "payload": payload[:LIMITE_PAYLOAD], "erro": (erro or "")[:2000] or None}


def _data_iso(valor, campo: str) -> str:
    try:
        return date.fromisoformat(str(valor)).isoformat()
    except ValueError as erro:
        raise ValueError(f"{campo} inválida: {valor!r}") from erro


class ValidarEvento(beam.DoFn):
    """Decodifica e valida a mensagem. Saída principal: evento normalizado."""

    def __init__(self):
        self.validos = Metrics.counter("cotacoes", "eventos_validos")
        self.invalidos = Metrics.counter("cotacoes", "eventos_invalidos")

    def process(self, mensagem, publicado=beam.DoFn.TimestampParam):
        bruto = mensagem.data.decode("utf-8", errors="replace") if hasattr(mensagem, "data") else str(mensagem)
        try:
            ev = json.loads(bruto)
            if not isinstance(ev, dict):
                raise ValueError("payload não é um objeto JSON")
            faltando = [c for c in CAMPOS_API if ev.get(c) in (None, "")]
            if faltando:
                raise ValueError(f"campos obrigatórios ausentes: {faltando}")
            preco = float(ev["preco_comum"])
            if preco <= 0:
                raise ValueError(f"preco_comum deve ser > 0: {preco}")
            ceasa = str(ev["ceasa"]).strip().upper()
            if len(ceasa) != 2:
                raise ValueError(f"ceasa inválida: {ev['ceasa']!r}")
            produto = str(ev["produto"]).strip().lower()
            normalizado = {
                "evento_id": str(ev["evento_id"]),
                "data": _data_iso(ev["data"], "data"),
                "data_cotacao_origem": (_data_iso(ev["data_cotacao_origem"], "data_cotacao_origem")
                                        if ev.get("data_cotacao_origem") else None),
                "ceasa": ceasa,
                "grupo": ev.get("grupo"),
                "produto": produto,
                "unique_id": f"{ceasa}__{produto}",
                "preco_minimo": float(ev["preco_minimo"]) if ev.get("preco_minimo") is not None else None,
                "preco_comum": preco,
                "preco_maximo": float(ev["preco_maximo"]) if ev.get("preco_maximo") is not None else None,
                "anomalia_injetada": ev.get("anomalia_injetada") if isinstance(ev.get("anomalia_injetada"), bool) else None,
                "gerado_em": ev.get("gerado_em"),
                "publicado_em": publicado.to_utc_datetime().replace(tzinfo=timezone.utc).isoformat(),
            }
        except (ValueError, TypeError, json.JSONDecodeError) as erro:
            self.invalidos.inc()
            yield beam.pvalue.TaggedOutput(REJEITADOS, rejeicao("validacao", "evento_invalido", bruto, str(erro)))
            return
        self.validos.inc()
        yield normalizado


class ErroPermanente(Exception):
    """A API recusou o pedido (4xx de conteúdo): repetir não adianta."""


class ErroTransitorio(Exception):
    """A API não respondeu bem depois de todas as tentativas."""


class ClassificarNaApi(beam.DoFn):
    """Chama POST /prever/lote para um lote de eventos e anexa o resultado a cada um."""

    def __init__(self, url_api: str, autenticar: bool = True, timeout_s: float = TIMEOUT_API_S,
                 tentativas: int = TENTATIVAS_API):
        self.url_api = url_api.rstrip("/")
        self.autenticar = autenticar
        self.timeout_s = timeout_s
        self.tentativas = tentativas
        self.lotes = Metrics.counter("cotacoes", "lotes_enviados")
        self.retentativas = Metrics.counter("cotacoes", "retentativas_api")
        self.enriquecidos = Metrics.counter("cotacoes", "eventos_enriquecidos")
        self.falhas_api = Metrics.counter("cotacoes", "eventos_rejeitados_api")
        self.latencia = Metrics.distribution("cotacoes", "latencia_api_ms")
        self.tamanho = Metrics.distribution("cotacoes", "tamanho_lote")

    def setup(self):
        import requests
        from requests.adapters import HTTPAdapter

        self.sessao = requests.Session()
        self.sessao.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=8))
        self._token, self._token_ate = None, 0.0

    def teardown(self):
        sessao = getattr(self, "sessao", None)
        if sessao:
            sessao.close()

    def _cabecalhos(self) -> dict:
        if not self.autenticar:
            return {}
        if self._token is None or time.time() > self._token_ate:
            import google.auth.transport.requests
            import google.oauth2.id_token

            self._token = google.oauth2.id_token.fetch_id_token(
                google.auth.transport.requests.Request(), self.url_api)
            self._token_ate = time.time() + RENOVAR_TOKEN_S
        return {"Authorization": f"Bearer {self._token}"}

    def _chamar(self, eventos: list[dict]) -> list[dict]:
        import requests

        corpo = {"eventos": [{c: e[c] for c in CAMPOS_API} for e in eventos]}
        ultimo = "sem resposta"
        for tentativa in range(1, self.tentativas + 1):
            try:
                r = self.sessao.post(f"{self.url_api}/prever/lote", json=corpo,
                                     headers=self._cabecalhos(), timeout=self.timeout_s)
            except requests.RequestException as erro:
                ultimo = f"rede: {erro!r}"
            else:
                if r.status_code == 200:
                    return r.json()["resultados"]
                if r.status_code in (400, 413, 422):
                    raise ErroPermanente(f"HTTP {r.status_code}: {r.text[:500]}")
                if r.status_code in (401, 403):
                    self._token = None  # força token novo na próxima tentativa
                ultimo = f"HTTP {r.status_code}: {r.text[:300]}"
            if tentativa < self.tentativas:
                self.retentativas.inc()
                time.sleep(min(0.5 * 2 ** tentativa, 8) + random.uniform(0, 0.3))
        raise ErroTransitorio(ultimo)

    def _rejeitar(self, eventos, motivo, erro):
        self.falhas_api.inc(len(eventos))
        for e in eventos:
            yield beam.pvalue.TaggedOutput(REJEITADOS, rejeicao("api", motivo, json.dumps(e, ensure_ascii=False), erro))

    def process(self, lote):
        _, eventos = lote
        eventos = list(eventos)
        self.lotes.inc()
        self.tamanho.update(len(eventos))
        inicio = time.perf_counter()
        try:
            resultados = self._chamar(eventos)
        except ErroPermanente as erro:
            # Um evento ruim não derruba o lote: isola chamando um a um
            if len(eventos) > 1:
                for e in eventos:
                    yield from self.process((None, [e]))
            else:
                yield from self._rejeitar(eventos, "api_recusou", str(erro))
            return
        except ErroTransitorio as erro:
            log.error("API indisponível para lote de %d eventos: %s", len(eventos), erro)
            yield from self._rejeitar(eventos, "api_indisponivel", str(erro))
            return
        ms = (time.perf_counter() - inicio) * 1000
        self.latencia.update(int(ms))

        por_id = {r["evento_id"]: r for r in resultados}
        fim = agora()
        for e in eventos:
            r = por_id.get(e["evento_id"])
            if r is None:
                yield from self._rejeitar([e], "api_sem_resposta_para_evento", None)
                continue
            self.enriquecidos.inc()
            yield anexar_resultado(e, r, fim, ms)


def anexar_resultado(evento: dict, resultado: dict, processado_em: datetime, latencia_api_ms: float) -> dict:
    """Evento + o que a API devolveu, no formato de silver.cotacoes_enriquecidas."""
    publicado = datetime.fromisoformat(evento["publicado_em"])
    return {
        **evento,
        "preco_previsto": resultado.get("preco_previsto"),
        "desvio_pct": resultado.get("desvio_pct"),
        "score": resultado.get("score"),
        "classe": resultado["classe"],
        "limiar_pct": resultado.get("limiar_pct"),
        "modelo": resultado.get("modelo"),
        "versao_id": resultado.get("versao_id"),
        "previsao_gerada_em": resultado.get("previsao_gerada_em"),
        "classificado_em": resultado.get("classificado_em"),
        "processado_em": processado_em.isoformat(),
        "latencia_ms": round((processado_em - publicado).total_seconds() * 1000, 1),
        "latencia_api_ms": round(latencia_api_ms, 1),
    }


def falha_bigquery(item) -> dict:
    """Linha recusada pelo BigQuery vira rejeição (etapa bigquery).

    O Beam entrega (tabela, linha, erros); versões antigas, (tabela, linha).
    """
    linha, erros = item, None
    if isinstance(item, tuple) and len(item) >= 2:
        linha = item[1]
        erros = item[2] if len(item) >= 3 else None
    return rejeicao("bigquery", "gravacao_recusada", json.dumps(linha, ensure_ascii=False, default=str),
                    json.dumps(erros, default=str) if erros else None)


def construir(p: beam.Pipeline, mensagens, url_api: str, autenticar: bool,
              janela_s: int = JANELA_S, tamanho_lote: int = TAMANHO_LOTE, espera_lote_s: int = ESPERA_LOTE_S):
    """Monta o grafo a partir de uma PCollection de mensagens. Devolve (enriquecidos, rejeitados).

    Separado da leitura e da escrita para os testes rodarem o mesmo grafo sem GCP.
    """
    validados = mensagens | "Validar" >> beam.ParDo(ValidarEvento()).with_outputs(REJEITADOS, main="validos")
    classificados = (
        validados.validos
        | "Janela" >> beam.WindowInto(window.FixedWindows(janela_s))
        | "Chave" >> beam.WithKeys(lambda _: "lote")
        | "Lotes" >> GroupIntoBatches.WithShardedKey(tamanho_lote, max_buffering_duration_secs=espera_lote_s)
        | "ClassificarNaApi" >> beam.ParDo(ClassificarNaApi(url_api, autenticar)).with_outputs(REJEITADOS, main="ok")
    )
    rejeitados = (validados[REJEITADOS], classificados[REJEITADOS]) | "JuntarRejeitados" >> beam.Flatten()
    return classificados.ok, rejeitados


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assinatura", default=ASSINATURA)
    parser.add_argument("--url_api", default=URL_API)
    parser.add_argument("--tabela_enriquecidas", default=TABELA_ENRIQUECIDAS)
    parser.add_argument("--tabela_rejeitadas", default=TABELA_REJEITADAS)
    parser.add_argument("--janela_s", type=int, default=JANELA_S)
    parser.add_argument("--tamanho_lote", type=int, default=TAMANHO_LOTE)
    parser.add_argument("--espera_lote_s", type=int, default=ESPERA_LOTE_S)
    args, beam_args = parser.parse_known_args(argv)

    opcoes = PipelineOptions(beam_args)
    opcoes.view_as(StandardOptions).streaming = True
    opcoes.view_as(SetupOptions).save_main_session = True

    from apache_beam.io.gcp.bigquery import BigQueryDisposition, RetryStrategy, WriteToBigQuery

    p = beam.Pipeline(options=opcoes)
    mensagens = p | "LerPubSub" >> beam.io.ReadFromPubSub(subscription=args.assinatura, with_attributes=True)
    enriquecidos, rejeitados = construir(p, mensagens, args.url_api, autenticar=True, janela_s=args.janela_s,
                                         tamanho_lote=args.tamanho_lote, espera_lote_s=args.espera_lote_s)
    gravacao = enriquecidos | "GravarEnriquecidas" >> WriteToBigQuery(
        args.tabela_enriquecidas,
        method=WriteToBigQuery.Method.STREAMING_INSERTS,
        create_disposition=BigQueryDisposition.CREATE_NEVER,
        write_disposition=BigQueryDisposition.WRITE_APPEND,
        insert_retry_strategy=RetryStrategy.RETRY_ON_TRANSIENT_ERROR,
    )
    recusadas = gravacao.failed_rows_with_errors | "FalhaBigQuery" >> beam.Map(falha_bigquery)
    ((rejeitados, recusadas) | "TodosRejeitados" >> beam.Flatten()
     | "GravarRejeitadas" >> WriteToBigQuery(
         args.tabela_rejeitadas,
         method=WriteToBigQuery.Method.STREAMING_INSERTS,
         create_disposition=BigQueryDisposition.CREATE_NEVER,
         write_disposition=BigQueryDisposition.WRITE_APPEND,
     ))

    resultado = p.run()
    # No Dataflow o job de streaming fica rodando sozinho: o lançador só submete e sai.
    # Localmente (DirectRunner) o processo é o próprio pipeline, então espera.
    if opcoes.view_as(StandardOptions).runner in (None, "DirectRunner"):
        resultado.wait_until_finish()
    else:
        log.info("Job submetido ao Dataflow: %s", getattr(resultado, "job_id", lambda: "?")())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()

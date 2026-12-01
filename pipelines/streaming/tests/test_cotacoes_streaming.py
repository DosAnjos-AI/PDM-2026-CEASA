"""Testes do pipeline de streaming sem GCP: o grafo real roda no DirectRunner (modo batch)
contra uma API falsa local que imita /prever/lote.

Rodar a partir de pipelines/streaming:
    pip install -r requirements-dev.txt && pytest -q
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import apache_beam as beam
import pytest
from apache_beam.io.gcp.pubsub import PubsubMessage
from apache_beam.testing.test_pipeline import TestPipeline
from apache_beam.transforms.window import TimestampedValue

import cotacoes_streaming as cs

PREVISTO = {"GO__tomate": 10.0}


class ApiFalsa(BaseHTTPRequestHandler):
    """Classifica como a API real; modo 'fora' responde 503 sempre."""
    modo = "ok"
    chamadas = 0

    def do_POST(self):  # noqa: N802
        type(self).chamadas += 1
        tamanho = int(self.headers["Content-Length"])
        corpo = json.loads(self.rfile.read(tamanho))
        if type(self).modo == "fora":
            self.send_response(503); self.end_headers(); return
        resultados = []
        for e in corpo["eventos"]:
            uid = f"{e['ceasa']}__{e['produto']}"
            prev = PREVISTO.get(uid)
            if prev is None:
                classe, desvio = "SEM_PREVISAO", None
            else:
                desvio = (e["preco_comum"] - prev) / prev * 100
                classe = "ACIMA_DO_ESPERADO" if desvio > 15 else "ABAIXO_DO_ESPERADO" if desvio < -15 else "NORMAL"
            resultados.append({"evento_id": e["evento_id"], "unique_id": uid, "preco_comum": e["preco_comum"],
                               "preco_previsto": prev, "desvio_pct": desvio, "score": None, "classe": classe,
                               "limiar_pct": 15.0, "modelo": "Chronos2", "versao_id": "v1",
                               "previsao_gerada_em": None, "classificado_em": "2026-12-01T12:00:00+00:00"})
        dados = json.dumps({"resultados": resultados}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def log_message(self, *_):
        pass


@pytest.fixture
def api():
    servidor = HTTPServer(("127.0.0.1", 0), ApiFalsa)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    ApiFalsa.modo, ApiFalsa.chamadas = "ok", 0
    yield f"http://127.0.0.1:{servidor.server_port}"
    servidor.shutdown()


def msg(**campos) -> PubsubMessage:
    base = {"evento_id": "e1", "data": "2026-12-01", "ceasa": "GO", "produto": "tomate", "preco_comum": 10.0,
            "anomalia_injetada": False, "gerado_em": "2026-12-01T12:00:00+00:00"}
    return PubsubMessage(json.dumps({**base, **campos}).encode(), {})


# Coletor no nível do módulo: o DoFn é serializado, mas a referência ao módulo é mantida
# (o DirectRunner roda no mesmo processo), então todos escrevem no mesmo dicionário.
SAIDA = {"ok": [], "rej": []}


class Coletar(beam.DoFn):
    def __init__(self, chave):
        self.chave = chave

    def process(self, x):
        SAIDA[self.chave].append(x)


def rodar(mensagens, url, **kw):
    """Roda o grafo e devolve (enriquecidos, rejeitados) coletados."""
    SAIDA["ok"], SAIDA["rej"] = [], []
    with TestPipeline() as p:
        entrada = p | beam.Create([TimestampedValue(m, 1764590400 + i) for i, m in enumerate(mensagens)])
        ok, rej = cs.construir(p, entrada, url, autenticar=False, **kw)
        ok | "c1" >> beam.ParDo(Coletar("ok"))
        rej | "c2" >> beam.ParDo(Coletar("rej"))
    return list(SAIDA["ok"]), list(SAIDA["rej"])


def test_enriquece_e_classifica(api):
    ok, rej = rodar([msg(evento_id="a", preco_comum=10.0), msg(evento_id="b", preco_comum=14.0),
                     msg(evento_id="c", preco_comum=7.0), msg(evento_id="d", produto="jabuticaba")], api)
    assert rej == []
    classes = {r["evento_id"]: r["classe"] for r in ok}
    assert classes == {"a": "NORMAL", "b": "ACIMA_DO_ESPERADO", "c": "ABAIXO_DO_ESPERADO", "d": "SEM_PREVISAO"}
    linha = next(r for r in ok if r["evento_id"] == "b")
    # payload original preservado + resultado anexado + controle
    assert linha["unique_id"] == "GO__tomate" and linha["preco_previsto"] == 10.0
    assert linha["anomalia_injetada"] is False
    assert linha["publicado_em"].startswith("2025-12-01T12:00")  # timestamp do elemento = publish time
    assert linha["latencia_ms"] is not None and linha["latencia_api_ms"] >= 0


def test_agrupa_em_lotes(api):
    rodar([msg(evento_id=str(i)) for i in range(25)], api, tamanho_lote=10)
    assert ApiFalsa.chamadas == 3  # 10 + 10 + 5, não 25 chamadas


def test_evento_invalido_vai_para_dead_letter(api):
    ruins = [PubsubMessage(b"isto nao e json", {}), msg(evento_id="x", preco_comum=-3),
             msg(evento_id="y", ceasa="GOIAS"), msg(evento_id="z", data="ontem")]
    ok, rej = rodar(ruins + [msg(evento_id="bom")], api)
    assert [r["evento_id"] for r in ok] == ["bom"]
    assert len(rej) == 4
    assert {r["etapa"] for r in rej} == {"validacao"}
    assert all(r["payload"] and r["erro"] for r in rej)


def test_normaliza_ceasa_e_produto(api):
    ok, _ = rodar([msg(ceasa="go", produto=" Tomate ")], api)
    assert ok[0]["unique_id"] == "GO__tomate"


def test_api_fora_do_ar_rejeita_sem_perder_evento(api, monkeypatch):
    ApiFalsa.modo = "fora"
    monkeypatch.setattr(cs.time, "sleep", lambda _: None)  # não esperar o backoff no teste
    ok, rej = rodar([msg(evento_id="a"), msg(evento_id="b")], api)
    assert ok == []
    assert {r["motivo"] for r in rej} == {"api_indisponivel"}
    assert len(rej) == 2
    assert ApiFalsa.chamadas == cs.TENTATIVAS_API  # tentou de novo antes de desistir


def test_falha_bigquery_vira_rejeicao():
    r = cs.falha_bigquery(("tabela", {"evento_id": "a"}, [{"reason": "invalid"}]))
    assert r["etapa"] == "bigquery" and "evento_id" in r["payload"] and "invalid" in r["erro"]

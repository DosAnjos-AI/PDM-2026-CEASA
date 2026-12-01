"""Testes da API com um carregador falso (sem BigQuery).

Rodar a partir de servicos/api_inferencia:
    pip install -r requirements-dev.txt && pytest -q
"""
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.classificacao import classificar
from app.esquemas import Classe, Evento
from app.main import criar_app
from app.previsoes import CachePrevisoes, Previsao

DIA = date(2026, 12, 1)
GERADO = datetime(2026, 11, 30, 17, 19, tzinfo=timezone.utc)
DIA2 = date(2026, 12, 2)
BASE = date(2026, 11, 30)
PREVISOES = [
    Previsao("GO__tomate", DIA, 10.0, "Chronos2", "v1", GERADO, True, 1, BASE, "r1"),
    Previsao("GO__tomate", DIA2, 10.5, "Chronos2", "v1", GERADO, True, 2, BASE, "r1"),
    Previsao("ES__cenoura", DIA, 2.5, "Chronos2", "v1", GERADO, True, 1, BASE, "r1"),
    # modelo de comparação: aparece em /previsao?modelos=todos, nunca na classificação
    Previsao("GO__tomate", DIA, 99.0, "Naive", "v1", GERADO, False, 1, BASE, "r1"),
]


def evento(**campos) -> dict:
    base = {"evento_id": "e1", "data": "2026-12-01", "ceasa": "GO", "produto": "tomate", "preco_comum": 10.0}
    return {**base, **campos}


@pytest.fixture
def cliente():
    cache = CachePrevisoes(lambda: PREVISOES, ttl_s=3600)
    with TestClient(criar_app(cache)) as c:
        yield c


# --- regra de classificação ---

@pytest.mark.parametrize("preco, classe", [
    (10.0, Classe.NORMAL),
    (11.5, Classe.NORMAL),    # +15%: no limite ainda é normal
    (11.6, Classe.ACIMA),
    (8.4, Classe.ABAIXO),
])
def test_classe_pelo_desvio(preco, classe):
    r = classificar(Evento(**evento(preco_comum=preco)), PREVISOES[0], limiar_pct=15)
    assert r.classe == classe


def test_desvio_e_score():
    r = classificar(Evento(**evento(preco_comum=13.0)), PREVISOES[0], limiar_pct=15)
    assert r.desvio_pct == 30.0
    assert r.score == 2.0
    assert r.preco_previsto == 10.0


def test_sem_previsao_nao_e_erro():
    r = classificar(Evento(**evento(produto="inexistente")), None, limiar_pct=15)
    assert r.classe == Classe.SEM_PREVISAO
    assert r.preco_previsto is None and r.score is None


# --- endpoints ---

def test_health_ok(cliente):
    r = cliente.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["series"] == 2
    assert "Server-Timing" in r.headers


def test_prever_normaliza_ceasa_e_produto(cliente):
    r = cliente.post("/prever", json=evento(ceasa="go", produto=" Tomate ", preco_comum=14.0))
    assert r.status_code == 200
    corpo = r.json()
    assert corpo["unique_id"] == "GO__tomate"
    assert corpo["classe"] == "ACIMA_DO_ESPERADO"


def test_prever_ignora_campos_extras(cliente):
    r = cliente.post("/prever", json=evento(grupo="fruta", preco_minimo=9.0, origem="teste"))
    assert r.status_code == 200


@pytest.mark.parametrize("ruim", [
    {"preco_comum": 0},
    {"preco_comum": -1},
    {"ceasa": "GOI"},
    {"data": "ontem"},
    {"evento_id": ""},
])
def test_prever_rejeita_evento_invalido(cliente, ruim):
    assert cliente.post("/prever", json=evento(**ruim)).status_code == 422


def test_lote(cliente):
    eventos = [evento(evento_id="a"), evento(evento_id="b", ceasa="ES", produto="cenoura", preco_comum=1.0),
               evento(evento_id="c", produto="nada")]
    r = cliente.post("/prever/lote", json={"eventos": eventos})
    assert r.status_code == 200
    classes = {x["evento_id"]: x["classe"] for x in r.json()["resultados"]}
    assert classes == {"a": "NORMAL", "b": "ABAIXO_DO_ESPERADO", "c": "SEM_PREVISAO"}


def test_lote_vazio_e_grande_demais(cliente, monkeypatch):
    assert cliente.post("/prever/lote", json={"eventos": []}).status_code == 422
    monkeypatch.setattr("app.config.MAX_LOTE", 2)
    r = cliente.post("/prever/lote", json={"eventos": [evento(evento_id=str(i)) for i in range(3)]})
    assert r.status_code == 413


# --- resiliência do cache ---

def test_sem_carga_boa_responde_503():
    def quebrado():
        raise RuntimeError("BigQuery fora")
    with TestClient(criar_app(CachePrevisoes(quebrado, ttl_s=3600))) as c:
        assert c.get("/health").status_code == 503
        assert c.post("/prever", json=evento()).status_code == 503


def test_falha_no_recarregamento_mantem_cache_antigo():
    chamadas = {"n": 0}

    def carregador():
        chamadas["n"] += 1
        if chamadas["n"] > 1:
            raise RuntimeError("BigQuery fora")
        return PREVISOES

    cache = CachePrevisoes(carregador, ttl_s=0)  # TTL zero: toda chamada tenta recarregar
    with TestClient(criar_app(cache)) as c:
        r = c.post("/prever", json=evento())
        assert r.status_code == 200 and r.json()["classe"] == "NORMAL"
        assert cache.ultimo_erro is not None


# --- previsão de preço (GET /previsao, GET /series) ---

def test_classificacao_usa_so_o_campeao(cliente):
    r = cliente.post("/prever", json=evento(preco_comum=10.0))
    assert r.json()["preco_previsto"] == 10.0 and r.json()["modelo"] == "Chronos2"


def test_previsao_de_uma_serie(cliente):
    r = cliente.get("/previsao", params={"ceasa": "go", "produto": "Tomate"})
    assert r.status_code == 200
    corpo = r.json()
    assert corpo["series"] == 1 and corpo["linhas"] == 2 and corpo["run_id"] == "r1"
    assert [p["ds"] for p in corpo["previsoes"]] == ["2026-12-01", "2026-12-02"]
    assert {p["modelo"] for p in corpo["previsoes"]} == {"Chronos2"}
    assert corpo["previsoes"][0]["horizonte"] == 1 and corpo["previsoes"][0]["ultima_semana"] == "2026-11-30"


def test_previsao_filtra_periodo_e_inclui_modelos_de_comparacao(cliente):
    r = cliente.get("/previsao", params={"ceasa": "GO", "produto": "tomate", "fim": "2026-12-01", "modelos": "todos"})
    modelos = {(p["modelo"], p["e_campeao"]) for p in r.json()["previsoes"]}
    assert modelos == {("Chronos2", True), ("Naive", False)}


def test_previsao_de_todas_as_series(cliente):
    corpo = cliente.get("/previsao", params={"modelos": "todos"}).json()
    assert corpo["series"] == 2 and corpo["linhas"] == 4


@pytest.mark.parametrize("params, codigo", [
    ({"ceasa": "GO", "produto": "jabuticaba"}, 404),
    ({"ceasa": "GO"}, 422),                                  # ceasa sem produto
    ({"inicio": "2026-12-05", "fim": "2026-12-01"}, 422),    # período invertido
    ({"modelos": "alguns"}, 422),
])
def test_previsao_erros(cliente, params, codigo):
    assert cliente.get("/previsao", params=params).status_code == codigo


def test_series(cliente):
    r = cliente.get("/series")
    assert r.status_code == 200
    series = {s["unique_id"]: s for s in r.json()}
    assert set(series) == {"ES__cenoura", "GO__tomate"}
    assert series["GO__tomate"]["ds_max"] == "2026-12-02" and series["GO__tomate"]["modelo_campeao"] == "Chronos2"

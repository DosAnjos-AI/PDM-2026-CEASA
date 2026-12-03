"""Espelho no Vertex AI: o que é registrado, a idempotência e o apelido de produção (sem acessar o GCP)."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from pipeline import vertex

CFG = yaml.safe_load((Path(__file__).resolve().parents[1] / "config" / "treino.yaml").read_text(encoding="utf-8"))
NOME_VALIDO = re.compile(r"^[a-z][a-z0-9-]{0,126}[a-z0-9]$")   # apelido e execução no Vertex
ROTULO_VALIDO = re.compile(r"^[a-z0-9_-]{1,63}$")


def _versao(versao_id: str, decisao: str = "fixada") -> dict:
    return {"versao_id": versao_id, "run_id": versao_id, "criado_em": datetime(2026, 11, 1, tzinfo=timezone.utc),
            "n_series": 2, "modelos_usados": json.dumps({"Chronos2": 2}), "mae_holdout_candidata": 0.46,
            "campeao_anterior": "naive", "mae_holdout_campeao": 0.5, "mae_holdout_naive": 0.45,
            "melhor_modelo_unico": "Chronos2", "mae_holdout_modelo_unico": 0.46, "decisao": decisao,
            "motivo": "Chronos2 definido pela equipe"}


def _execucao(run_id: str, experimento=None) -> dict:
    return {"run_id": run_id, "inicio": datetime(2026, 11, 1, 20, tzinfo=timezone.utc), "versao_codigo": "v0.9",
            "config": json.dumps(CFG), "hiperparametros": json.dumps({"LightGBM_otimizado": {"num_leaves": 15}}),
            "series_usadas": 2, "decisao": None if experimento else "fixada", "experimento": experimento}


class BigQueryFalso:
    def __init__(self, versoes, execucoes, producao):
        self.versoes, self.execucoes, self.producao = versoes, execucoes, producao

    def __call__(self, sql: str, params: dict) -> list[dict]:
        s = " ".join(sql.split())
        if "FROM `pdm-ceasa.mlops`.execucoes" in s:
            return self.execucoes
        if "versao_series" in s:
            return [{"versao_id": v, "unique_id": u, "modelo": "Chronos2"}
                    for v in params["ids"] for u in ("GO__chuchu", "MS__chuchu")]
        if ".versoes" in s:
            return self.versoes
        if "producao_atual" in s:
            return [{"versao_id": self.producao}]
        if ".metricas" in s:
            return [{"run_id": r, "periodo": p, "modelo": m, "mae": 0.5, "ganho_vs_naive": None if m == "Naive" else 0.02}
                    for r in params["ids"] for p in ("todas", "holdout") for m in ("Naive", "Chronos2")]
        raise AssertionError(f"consulta não prevista: {s[:120]}")


class VertexFalso:
    """Guarda em memória o que seria registrado no Vertex, com as mesmas regras de apelido."""

    def __init__(self):
        self.versoes: dict[str, dict] = {}       # version_id -> {"apelidos": [...], ...}
        self.execucoes: dict[str, dict] = {}

    def apelidos_registrados(self):
        return {v: list(d["apelidos"]) for v, d in self.versoes.items()}

    def registrar_versao(self, apelido, arquivos, descricao, rotulos):
        numero = str(len(self.versoes) + 1)
        self.versoes[numero] = {"apelidos": [apelido] + (["default"] if numero == "1" else []),
                                "arquivos": arquivos, "descricao": descricao, "rotulos": rotulos}

    def apontar(self, apelidos, apelido_alvo):
        alvo = next((v for v, d in self.versoes.items() if apelido_alvo in d["apelidos"]), None)
        if apelido_alvo and alvo is None:
            raise RuntimeError("apelido inexistente")
        for v, d in self.versoes.items():
            if v != alvo:
                d["apelidos"] = [a for a in d["apelidos"] if a not in apelidos]
        if alvo:
            self.versoes[alvo]["apelidos"] += [a for a in apelidos if a not in self.versoes[alvo]["apelidos"]]

    def execucoes_registradas(self):
        return set(self.execucoes)

    def registrar_execucao(self, nome, parametros, metricas):
        assert nome not in self.execucoes, "execução registrada duas vezes"
        self.execucoes[nome] = {"parametros": parametros, "metricas": metricas}

    def com_apelido(self, apelido):
        return [v for v, d in self.versoes.items() if apelido in d["apelidos"]]


V1, V2 = "20261117T200148_93c5ae", "20261124T200207_2e9765"


@pytest.fixture
def bq():
    return BigQueryFalso([_versao(V1), _versao(V2)], [_execucao(V1), _execucao(V2), _execucao("20261120T100000_aaaaaa", "so_go")], V2)


def test_registra_cada_versao_e_cada_treino(bq):
    vx = VertexFalso()
    resumo = vertex.sincronizar(bq, vx, CFG)
    assert resumo == {"versoes_registradas": 2, "execucoes_registradas": 3, "producao": V2}
    assert [d["apelidos"][0] for d in vx.versoes.values()] == [vertex.apelido_versao(V1), vertex.apelido_versao(V2)]
    assert len(vx.execucoes) == 3   # o experimento so_go também vai para o Experiments


def test_apelido_de_producao_e_versao_padrao_na_versao_em_producao(bq):
    vx = VertexFalso()
    vertex.sincronizar(bq, vx, CFG)
    em_producao = vx.com_apelido(vertex.apelido_versao(V2))
    assert vx.com_apelido("producao") == em_producao
    assert vx.com_apelido("default") == em_producao


def test_sincronizar_de_novo_nao_duplica(bq):
    vx = VertexFalso()
    vertex.sincronizar(bq, vx, CFG)
    resumo = vertex.sincronizar(bq, vx, CFG)
    assert resumo["versoes_registradas"] == 0 and resumo["execucoes_registradas"] == 0
    assert len(vx.versoes) == 2


def test_rollback_move_o_apelido_de_producao(bq):
    vx = VertexFalso()
    vertex.sincronizar(bq, vx, CFG)
    bq.producao = V1
    vertex.sincronizar(bq, vx, CFG)
    assert vx.com_apelido("producao") == vx.com_apelido(vertex.apelido_versao(V1))
    assert len(vx.com_apelido("default")) == 1


def test_rollback_para_o_naive_tira_o_apelido_de_producao(bq):
    vx = VertexFalso()
    vertex.sincronizar(bq, vx, CFG)
    bq.producao = "naive"
    assert vertex.sincronizar(bq, vx, CFG)["producao"] == "naive"
    assert vx.com_apelido("producao") == []


def test_treino_em_andamento_entra_com_a_propria_configuracao(bq):
    """A linha do treino atual só vai para mlops.execucoes no fim; ela chega como execucao_atual."""
    novo = "20261201T200136_fdb496"
    bq.versoes.append(_versao(novo))
    bq.producao = novo
    atual = {**_execucao(novo), "versao_codigo": "v1.0"}
    vx = VertexFalso()
    vertex.sincronizar(bq, vx, CFG, execucao_atual=atual)
    versao = vx.versoes[vx.com_apelido("producao")[0]]
    assert versao["rotulos"]["versao_codigo"] == "v1-0"
    assert json.loads(versao["arquivos"]["config.json"])["vertex"]["modelo_id"] == CFG["vertex"]["modelo_id"]
    assert vertex.nome_execucao(novo) in vx.execucoes


def test_pacote_traz_o_modelo_de_cada_serie_e_o_que_reproduz_a_previsao(bq):
    vx = VertexFalso()
    vertex.sincronizar(bq, vx, CFG)
    arquivos = vx.versoes["2"]["arquivos"]
    assert set(arquivos) == {"versao.json", "modelo_por_serie.json", "config.json", "hiperparametros.json"}
    assert json.loads(arquivos["modelo_por_serie.json"]) == {"GO__chuchu": "Chronos2", "MS__chuchu": "Chronos2"}
    manifesto = json.loads(arquivos["versao.json"])
    assert manifesto["versao_id"] == V2 and manifesto["imagem"] == CFG["vertex"]["imagem"]
    assert manifesto["pesos_chronos"] == ["amazon/chronos-2"]


def test_versao_sem_series_falha_em_vez_de_registrar_vazia(bq):
    bq.versoes.append(_versao("20261201T000000_semser"))
    original = bq.__call__

    class SemSeries(BigQueryFalso):
        def __call__(self, sql, params):
            linhas = original(sql, params)
            return [l for l in linhas if l.get("versao_id") != "20261201T000000_semser"] if "versao_series" in sql else linhas

    with pytest.raises(RuntimeError, match="sem linhas em versao_series"):
        vertex.sincronizar(SemSeries(bq.versoes, bq.execucoes, bq.producao), VertexFalso(), CFG)


def test_metricas_do_experimento_por_modelo_e_periodo(bq):
    vx = VertexFalso()
    vertex.sincronizar(bq, vx, CFG)
    metricas = vx.execucoes[vertex.nome_execucao(V2)]["metricas"]
    assert metricas["mae_holdout_chronos2"] == 0.5 and metricas["ganho_vs_naive_holdout_chronos2"] == 0.02
    assert "ganho_vs_naive_todas_naive" not in metricas   # o Naive não tem ganho sobre si mesmo
    parametros = vx.execucoes[vertex.nome_execucao(V2)]["parametros"]
    assert parametros["modelo_fixo"] == "Chronos2" and parametros["janelas_holdout"] == 4
    assert all(isinstance(v, (str, int, float)) for v in parametros.values())


@pytest.mark.parametrize("texto", [V1, "20261201T200136_FDB496", "x" * 200])
def test_nomes_e_rotulos_aceitos_pelo_vertex(texto):
    assert NOME_VALIDO.match(vertex.apelido_versao(texto))
    assert NOME_VALIDO.match(vertex.nome_execucao(texto))
    assert ROTULO_VALIDO.match(vertex.valor_rotulo(texto))
    for valor in vertex.rotulos(_versao(texto), _execucao(texto)).values():
        assert ROTULO_VALIDO.match(valor)


def test_espelhar_nao_derruba_a_execucao_quando_o_vertex_falha(monkeypatch, caplog):
    def falha(*a, **k):
        raise PermissionError("sem permissão no bucket")

    monkeypatch.setattr(vertex, "sincronizar_gcp", falha)
    erro = vertex.espelhar(None, CFG)
    assert erro.startswith("vertex: PermissionError")
    assert "ALERTA_VERTEX" in caplog.text


def test_espelhar_desligado_nao_faz_nada(monkeypatch):
    monkeypatch.setattr(vertex, "sincronizar_gcp", lambda *a, **k: pytest.fail("chamou o Vertex desligado"))
    assert vertex.espelhar(None, {**CFG, "vertex": {**CFG["vertex"], "ativo": False}}) is None
    assert vertex.espelhar(None, {k: v for k, v in CFG.items() if k != "vertex"}) is None

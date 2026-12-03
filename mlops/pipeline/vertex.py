"""Espelho das versões do modelo no Vertex AI: Model Registry e Experiments.

A fonte da verdade continua no BigQuery (mlops.versoes, versao_series, producao, execucoes e
metricas). Este módulo só reflete no Vertex o que o pipeline já decidiu:

- Model Registry: o modelo `vertex.modelo_id` ganha uma versão para cada linha de mlops.versoes.
  Cada versão aponta para um pacote no Cloud Storage (modelo escolhido por série, configuração,
  hiperparâmetros e métricas do holdout) e para a imagem do job treino-precos, que contém o código
  e os pesos do Chronos. O apelido `producao` (e a versão padrão) acompanha mlops.producao_atual,
  inclusive nos rollbacks. Cada versão tem também um apelido próprio, v-<versao_id>.
- Experiments: cada treino bem-sucedido vira uma execução do experimento `vertex.experimento`, com
  os parâmetros da configuração e o erro de cada modelo no walk-forward (todos os cortes e holdout).

Nada fica ligado: não cria endpoint nem TensorBoard. A previsão continua sendo feita pelo job
(pipeline.prever) e servida pela API de inferência. A imagem registrada é um job em lote, sem
servidor HTTP, então a versão não serve para ser implantada num endpoint do Vertex.

Sincronizar é idempotente: registra só o que falta e acerta o apelido. Roda no fim de cada treino e
de cada rollback, e à mão:
    python -m pipeline.vertex --sincronizar    # registra o que falta (também as versões antigas)
    python -m pipeline.vertex --listar         # mostra as versões registradas e os apelidos
"""
import argparse
import json
import logging
import re
from typing import Callable, Protocol

import yaml
from google.cloud import bigquery

from pipeline.campeao import VERSAO_NAIVE

log = logging.getLogger(__name__)

APELIDO_PADRAO = "default"   # apelido reservado do Vertex que marca a versão padrão do modelo


def nome_vertex(texto: str, prefixo: str) -> str:
    """Nome aceito pelo Vertex para apelido e execução: minúsculas, dígitos e hífen, começando por letra."""
    corpo = re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")
    return f"{prefixo}-{corpo}"[:128].rstrip("-")


def apelido_versao(versao_id: str) -> str:
    return nome_vertex(versao_id, "v")


def nome_execucao(run_id: str) -> str:
    return nome_vertex(run_id, "run")


def valor_rotulo(valor) -> str:
    """Valor de rótulo do Vertex: até 63 caracteres entre minúsculas, dígitos, _ e -."""
    return re.sub(r"[^a-z0-9_-]+", "-", str(valor).lower()).strip("-")[:63] or "nenhum"


def chave_metrica(texto: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", texto.lower()).strip("_")


def modelo_principal(modelos_usados: str | None) -> str:
    """Modelo usado no maior número de séries (modelos_usados é um JSON {modelo: n_series})."""
    contagem = json.loads(modelos_usados or "{}")
    return max(contagem, key=contagem.get) if contagem else "naive"


def rotulos(versao: dict, execucao: dict | None) -> dict[str, str]:
    return {
        "versao_id": valor_rotulo(versao["versao_id"]),
        "decisao": valor_rotulo(versao["decisao"]),
        "modelo_principal": valor_rotulo(modelo_principal(versao.get("modelos_usados"))),
        "versao_codigo": valor_rotulo((execucao or {}).get("versao_codigo") or "desconhecida"),
        "origem": "pipeline-mlops",
    }


def descricao(versao: dict) -> str:
    def fmt(v):
        return "n/d" if v is None else f"{v:.4f}"

    return (
        f"Versão {versao['versao_id']} ({versao['decisao']}): {versao['n_series']} séries; "
        f"modelos por série {versao.get('modelos_usados')}. MAE no holdout (R$/kg): candidata "
        f"{fmt(versao.get('mae_holdout_candidata'))}, Naive {fmt(versao.get('mae_holdout_naive'))}, campeão "
        f"anterior {versao.get('campeao_anterior')} {fmt(versao.get('mae_holdout_campeao'))}. "
        f"Motivo: {versao.get('motivo')}"
    )[:2000]


def pacote(versao: dict, series: dict[str, str], execucao: dict | None, cfg: dict) -> dict[str, str]:
    """Arquivos da versão no Cloud Storage: tudo o que é preciso para reproduzir a previsão dela."""
    execucao = execucao or {}
    config = json.loads(execucao["config"]) if execucao.get("config") else None
    chronos = sorted({m["repo"] for m in (config or cfg)["modelos"].values()
                      if m.get("tipo") == "chronos" and m.get("ativo")})
    manifesto = {
        **{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in versao.items()},
        "versao_codigo": execucao.get("versao_codigo"),
        "imagem": cfg["vertex"]["imagem"],
        "pesos_chronos": chronos,
        "fonte_da_verdade": f"{cfg['projeto']}.{cfg['dataset_mlops']}.versoes",
    }
    return {
        "versao.json": json.dumps(manifesto, ensure_ascii=False, indent=2),
        "modelo_por_serie.json": json.dumps(dict(sorted(series.items())), ensure_ascii=False, indent=2),
        "config.json": json.dumps(config, ensure_ascii=False, indent=2),
        "hiperparametros.json": execucao.get("hiperparametros") or "{}",
    }


def parametros_execucao(execucao: dict) -> dict:
    """Parâmetros do treino que entram no Vertex Experiments (só valores simples)."""
    cfg = json.loads(execucao["config"]) if execucao.get("config") else {}
    val = cfg.get("validacao", {})
    return {
        "run_id": execucao["run_id"],
        "inicio": execucao["inicio"].isoformat(),
        "versao_codigo": execucao.get("versao_codigo") or "dev",
        "experimento": execucao.get("experimento") or "producao",
        "decisao": execucao.get("decisao") or "nenhuma",
        "series_usadas": int(execucao.get("series_usadas") or 0),
        "modelos": ",".join(sorted(m for m, c in cfg.get("modelos", {}).items() if c.get("ativo"))),
        "modelo_fixo": cfg.get("campeao", {}).get("modelo_fixo") or "nenhum",
        "janelas": int(val.get("janelas", 0)),
        "janelas_holdout": int(val.get("janelas_holdout", 0)),
        "horizontes": ",".join(str(h) for h in val.get("horizontes", [])),
    }


def metricas_execucao(linhas: list[dict]) -> dict[str, float]:
    """MAE e ganho sobre o Naive de cada modelo, em todos os cortes e no holdout (horizonte 0 = todos)."""
    saida = {}
    for m in linhas:
        base = f"{m['periodo']}_{chave_metrica(m['modelo'])}"
        saida[f"mae_{base}"] = float(m["mae"])
        if m.get("ganho_vs_naive") is not None:
            saida[f"ganho_vs_naive_{base}"] = float(m["ganho_vs_naive"])
    return saida


class Vertex(Protocol):
    """O que a sincronização precisa do Vertex e do Cloud Storage (trocado por um falso nos testes)."""

    def apelidos_registrados(self) -> dict[str, list[str]]: ...
    def registrar_versao(self, apelido: str, arquivos: dict[str, str], descricao: str, rotulos: dict) -> None: ...
    def apontar(self, apelidos: list[str], apelido_alvo: str | None) -> None: ...
    def execucoes_registradas(self) -> set[str]: ...
    def registrar_execucao(self, nome: str, parametros: dict, metricas: dict) -> None: ...


def sincronizar(ler: Callable[[str, dict], list[dict]], vertex: Vertex, cfg: dict,
                execucao_atual: dict | None = None) -> dict:
    """Registra no Vertex as versões e os treinos que faltam e aponta o apelido de produção.

    `ler(sql, params)` consulta o BigQuery. `execucao_atual` é o treino em andamento, cuja linha em
    mlops.execucoes só é gravada no fim dele. Devolve um resumo do que foi feito.
    """
    ds = f"`{cfg['projeto']}.{cfg['dataset_mlops']}`"
    vcfg = cfg["vertex"]
    execucoes = {e["run_id"]: e for e in ler(f"""
        SELECT run_id, inicio, versao_codigo, config, hiperparametros, series_usadas, decisao, experimento
        FROM {ds}.execucoes
        WHERE status = 'sucesso' AND IFNULL(tipo, 'treino') = 'treino'
        ORDER BY inicio
    """, {})}
    if execucao_atual:
        execucoes[execucao_atual["run_id"]] = execucao_atual

    # 1. Model Registry: uma versão para cada linha de mlops.versoes que ainda não foi registrada
    registradas = vertex.apelidos_registrados()
    ja = {a for apelidos in registradas.values() for a in apelidos}
    versoes = ler(f"SELECT * FROM {ds}.versoes ORDER BY criado_em", {})
    novas = [v for v in versoes if apelido_versao(v["versao_id"]) not in ja]
    if novas:
        series: dict[str, dict[str, str]] = {}
        for s in ler(f"SELECT versao_id, unique_id, modelo FROM {ds}.versao_series WHERE versao_id IN UNNEST(@ids)",
                     {"ids": [v["versao_id"] for v in novas]}):
            series.setdefault(s["versao_id"], {})[s["unique_id"]] = s["modelo"]
        for v in novas:
            if not series.get(v["versao_id"]):
                raise RuntimeError(f"Versão {v['versao_id']} sem linhas em versao_series; não dá para registrá-la.")
            execucao = execucoes.get(v["run_id"])
            vertex.registrar_versao(apelido_versao(v["versao_id"]), pacote(v, series[v["versao_id"]], execucao, cfg),
                                    descricao(v), rotulos(v, execucao))
            log.info("Vertex: versão %s registrada", v["versao_id"])

    # 2. Apelido de produção segue mlops.producao_atual (o Naive não é uma versão registrada)
    atual = ler(f"SELECT versao_id FROM {ds}.producao_atual", {})
    em_producao = atual[0]["versao_id"] if atual else VERSAO_NAIVE
    alvo = None if em_producao == VERSAO_NAIVE else apelido_versao(em_producao)
    vertex.apontar([vcfg["apelido_producao"]], alvo)
    if alvo:
        vertex.apontar([APELIDO_PADRAO], alvo)
    log.info("Vertex: apelido %s -> %s", vcfg["apelido_producao"], alvo or "nenhuma versão (produção no Naive)")

    # 3. Experiments: uma execução por treino bem-sucedido que ainda não foi registrado
    feitas = vertex.execucoes_registradas()
    faltam = [r for r in execucoes if nome_execucao(r) not in feitas]
    if faltam:
        por_run: dict[str, list[dict]] = {}
        for m in ler(f"""
            SELECT run_id, periodo, modelo, mae, ganho_vs_naive
            FROM {ds}.metricas
            WHERE run_id IN UNNEST(@ids) AND horizonte = 0 AND periodo IN ('todas', 'holdout')
        """, {"ids": faltam}):
            por_run.setdefault(m["run_id"], []).append(m)
        for run_id in faltam:
            vertex.registrar_execucao(nome_execucao(run_id), parametros_execucao(execucoes[run_id]),
                                      metricas_execucao(por_run.get(run_id, [])))
            log.info("Vertex: execução %s registrada no experimento %s", run_id, vcfg["experimento"])

    return {"versoes_registradas": len(novas), "execucoes_registradas": len(faltam), "producao": em_producao}


class VertexGCP:
    """Implementação real: Vertex AI e Cloud Storage. As bibliotecas só são importadas aqui."""

    def __init__(self, cfg: dict):
        from google.cloud import aiplatform, storage

        self.ai = aiplatform
        self.cfg = cfg["vertex"]
        self.projeto = cfg["projeto"]
        aiplatform.init(project=self.projeto, location=self.cfg["regiao"])
        self.experimento = aiplatform.Experiment.get_or_create(
            self.cfg["experimento"], description="Treinos semanais do pipeline de previsão de preços das CEASAs")
        destino = self.cfg["artefatos"].removeprefix("gs://").rstrip("/")
        nome_bucket, _, self.prefixo = destino.partition("/")
        self.bucket = storage.Client(project=self.projeto).bucket(nome_bucket)

    def _modelo(self):
        from google.api_core.exceptions import NotFound

        try:
            return self.ai.Model(model_name=self.cfg["modelo_id"])
        except NotFound:
            return None

    def _registro(self):
        modelo = self._modelo()
        return self.ai.models.ModelRegistry(modelo) if modelo else None

    def apelidos_registrados(self) -> dict[str, list[str]]:
        registro = self._registro()
        if registro is None:
            return {}
        return {v.version_id: list(v.version_aliases or []) for v in registro.list_versions()}

    def registrar_versao(self, apelido: str, arquivos: dict[str, str], descricao: str, rotulos: dict) -> None:
        pasta = f"{self.prefixo}/{apelido}".lstrip("/")
        for nome, conteudo in arquivos.items():
            self.bucket.blob(f"{pasta}/{nome}").upload_from_string(conteudo, content_type="application/json")
        pai = self._modelo()
        self.ai.Model.upload(
            display_name=self.cfg["modelo_id"],
            model_id=None if pai else self.cfg["modelo_id"],
            parent_model=pai.resource_name if pai else None,
            is_default_version=pai is None,   # a versão padrão é acertada depois, junto com o apelido de produção
            version_aliases=[apelido],
            version_description=descricao,
            description="Previsão do preço diário por kg em 5 CEASAs (pipeline de MLOps, champion–challenger). "
                        "Espelho de pdm-ceasa.mlops.versoes; previsões servidas pelo job treino-precos e pela "
                        "API de inferência, não por endpoint do Vertex.",
            labels=rotulos,
            artifact_uri=f"gs://{self.bucket.name}/{pasta}",
            serving_container_image_uri=self.cfg["imagem"],
            serving_container_command=["python", "-m", "pipeline.prever"],
            sync=True,
        )

    def apontar(self, apelidos: list[str], apelido_alvo: str | None) -> None:
        registro = self._registro()
        if registro is None:
            return
        versoes = registro.list_versions()
        alvo = next((v.version_id for v in versoes if apelido_alvo in (v.version_aliases or [])), None)
        if apelido_alvo and alvo is None:
            raise RuntimeError(f"Nenhuma versão do modelo tem o apelido {apelido_alvo}.")
        for v in versoes:
            sobra = [a for a in apelidos if a in (v.version_aliases or []) and a != APELIDO_PADRAO]
            if sobra and v.version_id != alvo:
                registro.remove_version_aliases(sobra, v.version_id)
        if alvo:
            registro.add_version_aliases(apelidos, alvo)

    def execucoes_registradas(self) -> set[str]:
        return {r.name for r in self.ai.ExperimentRun.list(experiment=self.experimento)}

    def registrar_execucao(self, nome: str, parametros: dict, metricas: dict) -> None:
        execucao = self.ai.ExperimentRun.create(nome, experiment=self.experimento)
        execucao.log_params(parametros)
        if metricas:
            execucao.log_metrics(metricas)
        execucao.end_run()


def ler_bigquery(cliente: bigquery.Client) -> Callable[[str, dict], list[dict]]:
    def ler(sql: str, params: dict) -> list[dict]:
        parametros = [bigquery.ArrayQueryParameter(k, "STRING", v) for k, v in params.items()]
        job = cliente.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=parametros))
        return [dict(linha) for linha in job.result()]
    return ler


def sincronizar_gcp(cliente: bigquery.Client, cfg: dict, execucao_atual: dict | None = None) -> dict:
    return sincronizar(ler_bigquery(cliente), VertexGCP(cfg), cfg, execucao_atual)


def espelhar(cliente: bigquery.Client, cfg: dict, execucao_atual: dict | None = None) -> str | None:
    """Sincroniza no fim do treino ou do rollback. Devolve a mensagem de erro, ou None se deu certo.

    Uma falha aqui não derruba a execução: produção e previsões já foram gravadas no BigQuery, que é
    a fonte da verdade. O erro sai no log como ALERTA_VERTEX e a próxima sincronização completa o
    que faltou (ou rode python -m pipeline.vertex --sincronizar).
    """
    if not cfg.get("vertex", {}).get("ativo"):
        return None
    try:
        resumo = sincronizar_gcp(cliente, cfg, execucao_atual)
        log.info("Vertex sincronizado: %s", resumo)
        return None
    except Exception as erro:
        log.exception("ALERTA_VERTEX: falha ao espelhar as versões no Vertex AI")
        return f"vertex: {erro!r}"[:2000]


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = argparse.ArgumentParser()
    args.add_argument("--config", default="config/treino.yaml")
    acao = args.add_mutually_exclusive_group(required=True)
    acao.add_argument("--sincronizar", action="store_true", help="registra o que falta e acerta o apelido")
    acao.add_argument("--listar", action="store_true", help="mostra as versões registradas e os apelidos")
    args = args.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if not cfg.get("vertex", {}).get("ativo"):
        raise SystemExit(f"vertex.ativo não está ligado em {args.config}.")
    if args.listar:
        for versao, apelidos in sorted(VertexGCP(cfg).apelidos_registrados().items(), key=lambda x: int(x[0])):
            print(f"versão {versao:>3}: {', '.join(apelidos)}")
        return
    print(json.dumps(sincronizar_gcp(bigquery.Client(project=cfg["projeto"]), cfg), ensure_ascii=False))


if __name__ == "__main__":
    main()

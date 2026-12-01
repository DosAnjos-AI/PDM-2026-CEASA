"""Dados usados pela aplicação: a previsão vem da API de inferência; o resto, do BigQuery.

A aplicação só lê: tudo o que ela mostra foi gravado pelo pipeline (dataset mlops) ou vem das
camadas silver/gold. A previsão de preço é pedida à api-inferencia (Cloud Run), que serve as
previsões publicadas pelo MLOps; se a API não responder, o app lê a mesma view no BigQuery para
não sair do ar. Os resultados ficam em cache por 10 minutos.
"""
import json
import logging
import os
from datetime import date

import pandas as pd
import streamlit as st
from google.cloud import bigquery

import formato as f

PROJETO = os.environ.get("PROJETO", "pdm-ceasa")
URL_API = os.environ.get("API_INFERENCIA_URL", "https://api-inferencia-nyyrlqc3nq-uc.a.run.app")
TIMEOUT_API_S = 60
COLUNAS_PREVISAO = ["unique_id", "modelo", "ds", "horizonte", "yhat", "e_campeao", "ultima_semana", "gerado_em",
                    "run_id"]
log = logging.getLogger("app_precos")
MLOPS = f"`{PROJETO}.mlops`"
SILVER = f"`{PROJETO}.silver`"
GOLD = f"`{PROJETO}.gold`"
FUSO = "America/Sao_Paulo"

_TIPOS = {str: "STRING", int: "INT64", float: "FLOAT64", date: "DATE"}


@st.cache_resource
def _cliente() -> bigquery.Client:
    return bigquery.Client(project=PROJETO)


def _executar(sql: str, **params) -> pd.DataFrame:
    """Roda a consulta no BigQuery (sem cache; quem chama decide o tempo de cache)."""
    job_cfg = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter(k, _TIPOS[type(v)], v) for k, v in params.items()]
    )
    df = _cliente().query(sql, job_config=job_cfg).to_dataframe()
    # DATE chega como dbdate; o resto da aplicação trabalha com datetime64.
    for coluna in df.columns:
        if str(df[coluna].dtype) == "dbdate":
            df[coluna] = pd.to_datetime(df[coluna])
    return df


@st.cache_data(ttl=600, show_spinner="Consultando o BigQuery…")
def _consultar(sql: str, **params) -> pd.DataFrame:
    return _executar(sql, **params)


@st.cache_data(ttl=5, show_spinner=False)
def _consultar_ao_vivo(sql: str, **params) -> pd.DataFrame:
    """Cache de 5 s: a página de tempo real precisa ver o evento que acabou de chegar."""
    return _executar(sql, **params)


def ultima_execucao() -> pd.Series | None:
    """Última execução de produção que treinou e avaliou os modelos.

    Ignora as execuções "sem dados novos" e os experimentos, que não mexem na produção.
    """
    df = _consultar(f"""
        SELECT run_id, inicio, ultima_semana, series_usadas, decisao, tempos_s, versao_codigo, config
        FROM {MLOPS}.execucoes
        WHERE status = 'sucesso' AND decisao IS NOT NULL AND experimento IS NULL
        ORDER BY inicio DESC LIMIT 1
    """)
    return None if df.empty else df.iloc[0]


def config_da_execucao(execucao: pd.Series) -> dict:
    """Configuração gravada pela execução.

    Execuções até a v0.4 (preço semanal só da CEASA-GO) não têm os campos fonte.tipo,
    fonte.frequencia e validacao.horizontes; eles são preenchidos com os valores daquela época.
    """
    cfg = json.loads(execucao["config"])
    fonte = cfg.setdefault("fonte", {})
    fonte.setdefault("tipo", "analitica_semanal")
    fonte.setdefault("frequencia", "W-MON")
    val = cfg.setdefault("validacao", {})
    val.setdefault("horizontes", list(range(1, val.get("horizonte", 4) + 1)))
    return cfg


def tempos_da_execucao(execucao: pd.Series) -> dict:
    return json.loads(execucao["tempos_s"] or "{}")


def tipo_da_execucao(run_id: str) -> str:
    """treino (avaliação semanal), inferencia (atualização diária pelo Pub/Sub) ou desconhecido."""
    df = _consultar(f"SELECT IFNULL(tipo, 'treino') AS tipo FROM {MLOPS}.execucoes WHERE run_id = @run_id",
                    run_id=run_id)
    return df.iloc[0]["tipo"] if not df.empty else "desconhecido"


def ultima_verificacao() -> pd.Series | None:
    """Última inferência diária (início e status), tenha ela achado dado novo ou não."""
    df = _consultar(f"""
        SELECT inicio, status
        FROM {MLOPS}.execucoes
        WHERE tipo = 'inferencia' AND experimento IS NULL
        ORDER BY inicio DESC LIMIT 1
    """)
    return None if df.empty else df.iloc[0]


def producao_atual() -> str:
    df = _consultar(f"SELECT versao_id FROM {MLOPS}.producao_atual")
    return "naive" if df.empty else df.iloc[0]["versao_id"]


@st.cache_data(ttl=600, show_spinner="Buscando as previsões na API…")
def _previsoes_da_api() -> pd.DataFrame:
    """GET /previsao?modelos=todos na api-inferencia, com token de identidade da conta do app.

    A API é privada (IAM): no Cloud Run o token vem da conta app-precos; localmente, do ADC.
    Falha levanta exceção (e não fica em cache); quem chama decide o plano B.
    """
    import google.auth.transport.requests
    import google.oauth2.id_token
    import requests

    token = google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), URL_API)
    resposta = requests.get(f"{URL_API}/previsao", params={"modelos": "todos"},
                            headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT_API_S)
    resposta.raise_for_status()
    corpo = resposta.json()
    df = pd.DataFrame(corpo["previsoes"])
    df["gerado_em"] = pd.to_datetime(corpo["gerado_em"], utc=True)
    df["run_id"] = corpo["run_id"]
    df["ds"] = pd.to_datetime(df["ds"])
    df["ultima_semana"] = pd.to_datetime(df["ultima_semana"])
    return df[COLUNAS_PREVISAO]


def previsoes_atuais() -> pd.DataFrame:
    """Previsões publicadas (campeão e modelos de comparação).

    Vêm da API de inferência; se ela falhar, da view mlops.previsoes_atuais no BigQuery.
    A origem fica em df.attrs["fonte"] para a página mostrar.
    """
    try:
        df, fonte = _previsoes_da_api(), "api"
    except Exception as erro:  # noqa: BLE001 - qualquer falha da API cai no BigQuery
        log.warning("API de inferência indisponível (%r); lendo as previsões do BigQuery", erro)
        df, fonte = _consultar(f"""
            SELECT unique_id, modelo, ds, horizonte, yhat, e_campeao, ultima_semana, gerado_em, run_id
            FROM {MLOPS}.previsoes_atuais
        """), "bigquery"
    df = f.com_partes(df)
    df.attrs["fonte"] = fonte
    return df


def historico(unique_id: str, cfg: dict) -> pd.DataFrame:
    """Preço real de uma série (só períodos já fechados)."""
    ceasa, produto, classe = f.dividir(unique_id)
    if cfg["fonte"]["tipo"] == "silver_unificado":
        return _consultar(f"""
            SELECT data AS ds, {cfg['fonte']['coluna_preco']} AS y
            FROM `{PROJETO}.{cfg['fonte']['tabela']}`
            WHERE ceasa = @ceasa AND produto_canonico = @produto
            ORDER BY ds
        """, ceasa=ceasa, produto=produto)
    df = _consultar(f"""
        SELECT data_inicio_semana AS ds, {cfg['fonte']['coluna_preco']} AS y
        FROM `{PROJETO}.{cfg['fonte']['tabela']}`
        WHERE produto = @produto AND classe = @classe
        ORDER BY ds
    """, produto=produto, classe=int(classe))
    hoje = pd.Timestamp.now(tz=FUSO).tz_localize(None).normalize()
    return df[df["ds"] + pd.Timedelta(days=7) <= hoje]   # semana em andamento ainda não fechou


def faixa_do_dia(unique_id: str, dia: date, cfg: dict) -> pd.Series | None:
    """Menor e maior preço do boletim num dia (só na fonte silver, que guarda os dois)."""
    if cfg["fonte"]["tipo"] != "silver_unificado":
        return None
    ceasa, produto, _ = f.dividir(unique_id)
    df = _consultar(f"""
        SELECT preco_minimo AS minimo, preco_maximo AS maximo
        FROM `{PROJETO}.{cfg['fonte']['tabela']}`
        WHERE ceasa = @ceasa AND produto_canonico = @produto AND data = @dia
    """, ceasa=ceasa, produto=produto, dia=dia)
    return None if df.empty else df.iloc[0]


def produto_em_todas_as_ceasas(produto: str, desde: date, cfg: dict) -> pd.DataFrame:
    """Preço diário de um produto em todas as CEASAs (só na fonte silver, em R$/kg)."""
    return _consultar(f"""
        SELECT ceasa, data AS ds, {cfg['fonte']['coluna_preco']} AS y
        FROM `{PROJETO}.{cfg['fonte']['tabela']}`
        WHERE produto_canonico = @produto AND data >= @desde
        ORDER BY ceasa, ds
    """, produto=produto, desde=desde)


def ultimos_precos(previsoes: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Preço real na última data de cada série (a base de onde as previsões partem)."""
    desde = (previsoes["ultima_semana"].min() - pd.Timedelta(days=1)).date()
    if cfg["fonte"]["tipo"] == "silver_unificado":
        df = _consultar(f"""
            SELECT CONCAT(ceasa, '__', produto_canonico) AS unique_id, data AS ds, {cfg['fonte']['coluna_preco']} AS y
            FROM `{PROJETO}.{cfg['fonte']['tabela']}`
            WHERE data >= @desde
        """, desde=desde)
    else:
        df = _consultar(f"""
            SELECT CONCAT(produto, '__c', CAST(classe AS STRING)) AS unique_id, data_inicio_semana AS ds,
                   {cfg['fonte']['coluna_preco']} AS y
            FROM `{PROJETO}.{cfg['fonte']['tabela']}`
            WHERE data_inicio_semana >= @desde
        """, desde=desde)
    base = previsoes[["unique_id", "ultima_semana"]].drop_duplicates()
    return base.merge(df, left_on=["unique_id", "ultima_semana"], right_on=["unique_id", "ds"])[["unique_id", "y"]]


def previsoes_cv(run_id: str, unique_id: str) -> pd.DataFrame:
    return _consultar(f"""
        SELECT modelo, cutoff, ds, horizonte, y, yhat
        FROM {MLOPS}.previsoes_cv
        WHERE run_id = @run_id AND unique_id = @uid
        ORDER BY modelo, cutoff, ds
    """, run_id=run_id, uid=unique_id)


def cortes_cv(run_id: str) -> list[pd.Timestamp]:
    """Datas de corte do walk-forward da execução (as mesmas para todas as séries)."""
    df = _consultar(f"SELECT DISTINCT cutoff FROM {MLOPS}.previsoes_cv WHERE run_id = @run_id ORDER BY cutoff",
                    run_id=run_id)
    return list(df["cutoff"])


def series_cv(run_id: str) -> list[str]:
    df = _consultar(f"SELECT DISTINCT unique_id FROM {MLOPS}.previsoes_cv WHERE run_id = @run_id", run_id=run_id)
    return df["unique_id"].tolist()


def metricas(run_id: str) -> pd.DataFrame:
    return _consultar(f"""
        SELECT periodo, modelo, horizonte, n, mae, rmse, wape, r2, ganho_vs_naive
        FROM {MLOPS}.metricas
        WHERE run_id = @run_id
    """, run_id=run_id)


def metricas_serie(run_id: str) -> pd.DataFrame:
    df = _consultar(f"""
        SELECT modelo, unique_id, n, mae
        FROM {MLOPS}.metricas_serie
        WHERE run_id = @run_id
    """, run_id=run_id)
    return f.com_partes(df)


def execucoes() -> pd.DataFrame:
    return _consultar(f"""
        SELECT e.run_id, e.inicio, e.fim, e.status, e.origem, e.versao_codigo, e.ultima_semana,
               e.series_usadas, e.decisao, e.erro, e.experimento, IFNULL(e.tipo, 'treino') AS tipo,
               c.segundos_cobrados, c.custo_usd
        FROM {MLOPS}.execucoes e
        LEFT JOIN {MLOPS}.custo_execucoes c USING (run_id)
        ORDER BY e.inicio DESC
    """)


def versoes() -> pd.DataFrame:
    return _consultar(f"""
        SELECT versao_id, criado_em, n_series, modelos_usados, mae_holdout_candidata, campeao_anterior,
               mae_holdout_campeao, mae_holdout_naive, melhor_modelo_unico, mae_holdout_modelo_unico,
               decisao, motivo
        FROM {MLOPS}.versoes
        ORDER BY criado_em DESC
    """)


def historico_producao() -> pd.DataFrame:
    return _consultar(f"SELECT em, versao_id, tipo, motivo FROM {MLOPS}.producao ORDER BY em DESC")


# --- Tempo real: resultado do pipeline de streaming (Pub/Sub -> Dataflow -> API -> BigQuery) ---

def eventos_recentes(minutos: int) -> pd.DataFrame:
    """Eventos classificados nos últimos `minutos`, um por evento_id (o Pub/Sub pode repetir)."""
    return _consultar_ao_vivo(f"""
        SELECT evento_id, processado_em, publicado_em, ceasa, produto, preco_comum, preco_previsto,
               desvio_pct, score, classe, anomalia_injetada, latencia_ms, latencia_api_ms, modelo
        FROM {SILVER}.cotacoes_enriquecidas
        WHERE processado_em > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @minutos MINUTE)
        QUALIFY ROW_NUMBER() OVER (PARTITION BY evento_id ORDER BY processado_em) = 1
        ORDER BY processado_em DESC
        LIMIT 1000
    """, minutos=minutos)


def rejeitados_recentes(minutos: int) -> pd.DataFrame:
    return _consultar_ao_vivo(f"""
        SELECT etapa, motivo, COUNT(*) AS eventos
        FROM {SILVER}.cotacoes_rejeitadas
        WHERE recebido_em > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @minutos MINUTE)
        GROUP BY etapa, motivo
    """, minutos=minutos)


def alertas_do_dia() -> pd.DataFrame:
    """Séries com alerta hoje na gold (alertas_preco_diario), do maior score para o menor."""
    return _consultar_ao_vivo(f"""
        SELECT ceasa, produto, situacao, eventos, preco_medio, preco_previsto, desvio_medio_pct,
               score_maximo, ultimo_evento_em
        FROM {GOLD}.alertas_preco_diario
        WHERE data = CURRENT_DATE('{FUSO}') AND situacao IN ('ALERTA_ALTA', 'ALERTA_BAIXA')
        ORDER BY score_maximo DESC
        LIMIT 30
    """)

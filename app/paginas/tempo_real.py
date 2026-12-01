"""Eventos em tempo real: o resultado do pipeline de streaming, lido do BigQuery.

Cada cotação publicada no Pub/Sub passa pelo Dataflow, que chama a API de inferência no
Cloud Run e grava o evento com a classificação em silver.cotacoes_enriquecidas. Esta página
só lê essa tabela (e a gold de alertas): não chama a API.
"""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import dados
import formato as f

# --- Configuração ---
ATUALIZAR_A_CADA = "5s"
JANELAS = {"Últimos 15 minutos": 15, "Última hora": 60, "Últimas 24 horas": 24 * 60}
CORES = {"ACIMA_DO_ESPERADO": "#DC2626", "NORMAL": "#16A34A", "ABAIXO_DO_ESPERADO": "#2563EB",
         "SEM_PREVISAO": "#9CA3AF"}
ROTULOS = {"ACIMA_DO_ESPERADO": "Acima do esperado", "NORMAL": "Normal",
           "ABAIXO_DO_ESPERADO": "Abaixo do esperado", "SEM_PREVISAO": "Sem previsão"}

st.title("Eventos em tempo real")
st.caption(
    "Cotações publicadas no Pub/Sub passam pelo Dataflow, que chama a API de inferência no Cloud Run e grava "
    "cada evento com a classificação no BigQuery. A página se atualiza sozinha a cada 5 segundos."
)
janela = st.segmented_control("Janela", list(JANELAS), default="Última hora", key="janela_tempo_real")
minutos = JANELAS[janela or "Última hora"]


@st.fragment(run_every=ATUALIZAR_A_CADA)
def painel(minutos: int) -> None:
    eventos = dados.eventos_recentes(minutos)
    rejeitados = dados.rejeitados_recentes(minutos)
    total_rejeitados = int(rejeitados["eventos"].sum()) if not rejeitados.empty else 0

    if eventos.empty:
        st.info("Nenhum evento nesta janela. Para gerar eventos, dispare a DAG **streaming_ponta_a_ponta** "
                "no Airflow (o job do Dataflow precisa estar ligado).", icon=":material/hourglass_empty:")
        return

    contagem = eventos["classe"].value_counts()
    k = st.columns(6)
    k[0].metric("Eventos classificados", len(eventos))
    k[1].metric("Acima do esperado", int(contagem.get("ACIMA_DO_ESPERADO", 0)))
    k[2].metric("Normais", int(contagem.get("NORMAL", 0)))
    k[3].metric("Abaixo do esperado", int(contagem.get("ABAIXO_DO_ESPERADO", 0)))
    k[4].metric("Latência p50", f"{eventos['latencia_ms'].median() / 1000:.1f} s".replace(".", ","),
                help="Da publicação no Pub/Sub até a gravação no BigQuery.")
    k[5].metric("Rejeitados", total_rejeitados, help="Eventos na dead letter (silver.cotacoes_rejeitadas).")
    st.caption(f"Último evento às {f.hora_local(eventos['processado_em'].max()).strftime('%H:%M:%S')}.")

    # Desvio de cada evento em relação à previsão do campeão, ao longo do tempo
    fig = go.Figure()
    for classe, cor in CORES.items():
        parte = eventos[eventos["classe"] == classe]
        if parte.empty:
            continue
        fig.add_scatter(
            x=parte["processado_em"].map(f.hora_local), y=parte["desvio_pct"], mode="markers",
            name=ROTULOS[classe], marker=dict(color=cor, size=9, opacity=0.85),
            customdata=parte[["ceasa", "produto", "preco_comum", "preco_previsto"]],
            hovertemplate="%{customdata[0]} · %{customdata[1]}<br>preço R$ %{customdata[2]:.2f} · "
                          "previsto R$ %{customdata[3]:.2f}<br>desvio %{y:.1f}%<extra></extra>",
        )
    # Faixa do NORMAL: score = |desvio| / limiar, então o limiar sai dos próprios eventos
    com_score = eventos[(eventos["score"] > 0) & eventos["desvio_pct"].notna()]
    limiar = float((com_score["desvio_pct"].abs() / com_score["score"]).median()) if not com_score.empty else 15.0
    for y in (limiar, -limiar):
        fig.add_hline(y=y, line_dash="dot", line_color="#9CA3AF")
    fig.update_layout(yaxis_title="Desvio em relação à previsão (%)", xaxis_title=None, height=360,
                      margin=dict(l=10, r=10, t=10, b=10), legend=dict(orientation="h", y=1.08))
    st.plotly_chart(fig, width="stretch")

    esquerda, direita = st.columns([3, 2])
    with esquerda:
        st.subheader("Últimos eventos")
        ultimos = eventos.head(25).assign(
            Hora=lambda d: d["processado_em"].map(lambda v: f.hora_local(v).strftime("%H:%M:%S")),
            Produto=lambda d: d["produto"].map(f.nome_produto),
            Preço=lambda d: d["preco_comum"].map(f.brl),
            Previsto=lambda d: d["preco_previsto"].map(f.brl),
            Desvio=lambda d: d["desvio_pct"].map(lambda v: "—" if pd.isna(v) else f"{v:+.1f}%".replace(".", ",")),
            Classe=lambda d: d["classe"].map(ROTULOS),
        )
        st.dataframe(ultimos[["Hora", "ceasa", "Produto", "Preço", "Previsto", "Desvio", "Classe"]]
                     .rename(columns={"ceasa": "CEASA"}), hide_index=True, width="stretch")
    with direita:
        st.subheader("Alertas do dia (gold)")
        alertas = dados.alertas_do_dia()
        if alertas.empty:
            st.write("Nenhuma série em alerta hoje.")
        else:
            st.dataframe(alertas.assign(
                Série=lambda d: d["ceasa"] + " · " + d["produto"].map(f.nome_produto),
                Situação=lambda d: d["situacao"].map({"ALERTA_ALTA": "Alta", "ALERTA_BAIXA": "Baixa"}),
                Desvio=lambda d: d["desvio_medio_pct"].map(lambda v: f"{v:+.1f}%".replace(".", ",")),
            )[["Série", "Situação", "Desvio", "eventos"]].rename(columns={"eventos": "Eventos"}),
                hide_index=True, width="stretch")
        if total_rejeitados:
            st.warning(f"{total_rejeitados} evento(s) rejeitado(s) na janela: "
                       + ", ".join(f"{r.etapa}/{r.motivo} ({r.eventos})" for r in rejeitados.itertuples()))


painel(minutos)

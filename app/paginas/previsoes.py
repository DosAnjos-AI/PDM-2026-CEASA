from html import escape

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import componentes
import dados
import destaques as d
import estilo
import formato as f

st.title("Previsões de preço")

execucao = dados.ultima_execucao()
prev = dados.previsoes_atuais()
st.caption(":material/api: Previsões servidas pela API de inferência (Cloud Run)."
           if prev.attrs.get("fonte") == "api" else
           ":material/database: API de inferência indisponível: previsões lidas direto do BigQuery.")
if execucao is None or prev.empty:
    st.info("Ainda não há previsões publicadas. Elas aparecem depois da primeira execução do pipeline.")
    st.stop()

cfg = dados.config_da_execucao(execucao)
# As séries de CEASA atrasada vão além (cobrem também os dias até hoje); a legenda usa as atualizadas.
h_max = int(prev.loc[prev["ultima_semana"] == prev["ultima_semana"].max(), "horizonte"].max())
origem = {
    "inferencia": "atualização disparada pelo Pub/Sub quando a silver recebe dado novo",
    "treino": "treino semanal",
}.get(dados.tipo_da_execucao(prev["run_id"].iloc[0]), "execução do pipeline")
st.caption(
    f"Preço comum em {f.unidade(cfg)} · previsões para até {f.rotulo_horizonte(h_max, cfg)} à frente · "
    f"geradas em {f.data_hora_local(prev['gerado_em'].max())} com dados até {f.data(prev['ultima_semana'].max())} "
    f"({origem})"
)

# A inferência diária roda a cada regravação da silver. Sem dado novo (no fim de semana a coleta não
# roda), as previsões não mudam; a legenda mostra que a verificação aconteceu mesmo assim.
verificacao = dados.ultima_verificacao()
if verificacao is not None and f.hora_local(verificacao["inicio"]) > f.hora_local(prev["gerado_em"].max()):
    quando = f.hora_local(verificacao["inicio"])
    if verificacao["status"] == "falhou":
        st.warning(
            f"A última verificação de dados novos, em {f.data_hora_local(quando)}, falhou. As previsões abaixo "
            "são da última execução que deu certo."
        )
    elif verificacao["status"] == "sem_dados_novos":
        motivo = " (no fim de semana a coleta não roda)" if quando.dayofweek >= 5 else ""
        st.caption(
            f"Última verificação: {f.data_hora_local(quando)}, sem dado novo na silver{motivo}, então as "
            "previsões continuam as mesmas."
        )

uid = componentes.escolher_serie(sorted(prev["unique_id"].unique()), "previsoes")
ceasa, produto, _ = f.dividir(uid)
p = prev[prev["unique_id"] == uid].sort_values("ds")
ultima = pd.Timestamp(p["ultima_semana"].iloc[0])
oficial = p[p["e_campeao"]].sort_values("ds")
outros = p[~p["e_campeao"]]
modelo_oficial = oficial["modelo"].iloc[0]
# Numa CEASA atrasada o horizonte conta a partir do último dado dela, e a previsão publicada começa
# hoje (ver pipeline/previsao.py): desloc é quantos períodos a mais do que numa série atualizada.
publicados = cfg["validacao"].get("horizontes_previsao") or cfg["validacao"]["horizontes"]
desloc = int(oficial["horizonte"].min()) - min(publicados)

hist = dados.historico(uid, cfg)
base = hist.loc[hist["ds"] == ultima, "y"]
ultimo_preco = float(base.iloc[0]) if not base.empty else float("nan")
silver = cfg["fonte"]["tipo"] == "silver_unificado"
unidade = "/kg" if silver else ""
barato = "barata" if f.feminino(produto) else "barato"


def variacao(valor: float) -> float:
    """Variação em relação ao último preço (NaN se ele não existir)."""
    return valor / ultimo_preco - 1 if pd.notna(ultimo_preco) and ultimo_preco > 0 else float("nan")


if ultima < prev["ultima_semana"].max() and desloc > 0:
    st.warning(
        f"Os dados da {f.CEASAS.get(ceasa, ceasa)} vão só até {f.data(ultima)}. Para mostrar os próximos dias, os "
        f"modelos preveem a partir dessa data: de {f.rotulo_horizonte(int(oficial['horizonte'].min()), cfg)} a "
        f"{f.rotulo_horizonte(int(oficial['horizonte'].max()), cfg)} à frente, além dos "
        f"{f.rotulo_horizonte(max(cfg['validacao']['horizontes']), cfg)} em que eles foram testados, então "
        "valem só como referência. Elas se atualizam quando a CEASA voltar a ser carregada na silver."
    )
elif ultima < prev["ultima_semana"].max():
    st.warning(
        f"Os dados da {f.CEASAS.get(ceasa, ceasa)} vão só até {f.data(ultima)}, então as previsões partem dessa "
        "data. Elas se atualizam quando a CEASA voltar a ser carregada na silver."
    )

# Cartão do preço atual, com os destaques do histórico em pílulas
todas = dados.produto_em_todas_as_ceasas(produto, (ultima - pd.Timedelta(days=182)).date(), cfg) if silver else None
faixa = dados.faixa_do_dia(uid, ultima.date(), cfg)
extremos = d.extremos(hist, ultima)
etiquetas = []
tendencia = d.tendencia(hist, ultima)
if tendencia is not None:
    dica = "Média dos últimos 7 dias comparada com a de 3 meses antes"
    if abs(tendencia) < 0.02:
        etiquetas.append(estilo.etiqueta(f"estável no trimestre ({f.pct(tendencia)})", "estavel", dica=dica))
    elif tendencia > 0:
        etiquetas.append(estilo.etiqueta(f"em alta no trimestre ({f.pct(tendencia)})", "alta", "alta", dica))
    else:
        etiquetas.append(estilo.etiqueta(f"em queda no trimestre ({f.pct(tendencia)})", "queda", "queda", dica))
if extremos:
    etiquetas.append(estilo.etiqueta(f"pico {f.brl(extremos['pico'])} em {d.mes_ano(extremos['data_pico'])}",
                                     "pico", dica="Maior preço dos últimos 2 anos"))
    etiquetas.append(estilo.etiqueta(f"mínima {f.brl(extremos['minima'])} em {d.mes_ano(extremos['data_minima'])}",
                                     "minima", dica="Menor preço dos últimos 2 anos"))
    if extremos["variacao"] is not None:
        etiquetas.append(estilo.etiqueta(f"variou {extremos['variacao']:.0%} em 2 anos", "variacao",
                                         dica="Do menor ao maior preço dos últimos 2 anos"))
comparacao = d.comparar_ceasas(todas, ceasa, ultima)
if comparacao:
    dica = "Preço comum no último dia com dado de cada CEASA (as atrasadas ficam de fora)"
    if comparacao["diferenca"] > 0:
        etiquetas.append(estilo.etiqueta(
            f"{comparacao['diferenca']:.0%} mais {barato} em {comparacao['ceasa']} ({f.brl(comparacao['preco'])})",
            "mapa", dica=dica))
    else:
        etiquetas.append(estilo.etiqueta(f"o menor preço entre {comparacao['n_ceasas']} CEASAs", "mapa", "queda", dica))
mes = d.mes_mais_barato(hist, ultima)
if mes:
    etiquetas.append(estilo.etiqueta(f"costuma ficar mais {barato} em {d.MESES[mes - 1]}", "calendario",
                                     dica="Últimos 5 anos completos, comparando cada mês com a média do próprio ano"))

if faixa is not None and pd.notna(faixa["minimo"]) and pd.notna(faixa["maximo"]) and faixa["maximo"] > faixa["minimo"]:
    frase = (f"No dia, a cotação foi de {estilo.negrito(f.brl(faixa['minimo']))} a "
             f"{estilo.negrito(f.brl(faixa['maximo']) + unidade)}, do menor ao maior preço do boletim — "
             "o valor acima é o mais comum.")
else:
    frase = "O valor acima é o preço mais comum do dia no boletim da CEASA."
nota = "Preço de atacado na central de abastecimento."
if extremos:
    nota += f" Média de 2 anos: {f.brl(extremos['media'])}{unidade}."
nota += f" Fonte: boletim da {f.CEASAS.get(ceasa, ceasa).split(' · ')[0]}."

st.html(estilo.cartao(
    titulo=f"Preço d{'a' if f.feminino(produto) else 'o'} <em>{escape(f.nome_produto(produto))}</em>",
    subtitulo=f"{f.CEASAS.get(ceasa, ceasa)} · atacado",
    rotulo="Preço atual", valor=f.brl(ultimo_preco), unidade=unidade, pilula=f"cotação de {f.data(ultima)}",
    frase=frase, nota=escape(nota), etiquetas=etiquetas,
))

# Cartão da previsão: qualquer data prevista pelo modelo oficial (até h_max à frente do último dado)
st.subheader("Para onde o preço vai")
datas = list(oficial["ds"])
horizonte_da_data = dict(zip(oficial["ds"], oficial["horizonte"]))
padrao = next((dt for dt in datas if horizonte_da_data[dt] == 7 + desloc), datas[-1])
data_alvo = st.select_slider(
    "Data da previsão", options=datas, value=padrao,
    format_func=lambda dt: f"{dt:%d/%m} (+{f.rotulo_horizonte(horizonte_da_data[dt], cfg)})",
)
h_alvo = horizonte_da_data[data_alvo]
previsto = float(oficial.loc[oficial["ds"] == data_alvo, "yhat"].iloc[0])
real = hist.loc[hist["ds"] == data_alvo, "y"]
mudanca = variacao(previsto)

resultado = ""
if not real.empty:
    erro = previsto - float(real.iloc[0])
    resultado = (f"Essa data já passou: o preço real foi {estilo.negrito(f.brl(float(real.iloc[0])) + unidade)}. "
                 f"A previsão errou por {estilo.negrito(f.brl(abs(erro)))} ({'acima' if erro > 0 else 'abaixo'} do real).")
metricas_serie = dados.metricas_serie(execucao["run_id"])
erro_medio = metricas_serie.loc[(metricas_serie["unique_id"] == uid) & (metricas_serie["modelo"] == modelo_oficial),
                                "mae"]
etiquetas_horizonte = []
for h in [x + desloc for x in cfg["validacao"]["horizontes"]]:
    linha = oficial[oficial["horizonte"] == h]
    if not linha.empty:
        valor = float(linha["yhat"].iloc[0])
        etiquetas_horizonte.append(estilo.etiqueta(
            f"em {f.rotulo_horizonte(h, cfg)}: {f.brl(valor)} ({f.pct(variacao(valor))})", "relogio",
            "escolhida" if h == h_alvo else "", f.dia_da_semana(linha["ds"].iloc[0]),
        ))

st.html(estilo.cartao(
    rotulo=f"Previsão para {f.dia_da_semana(data_alvo)} · {f.rotulo_horizonte(h_alvo, cfg)} à frente",
    valor=f.brl(previsto), unidade=unidade,
    pilula=f"{f.pct(mudanca)} em relação ao último preço",
    tom_pilula="" if pd.isna(mudanca) or abs(mudanca) < 0.005 else ("alta" if mudanca > 0 else "queda"),
    frase=(f"Previsão do {estilo.negrito(modelo_oficial)}, o modelo em produção, feita com os dados até "
           f"{f.data(ultima)}."),
    nota=escape(
        f"{modelo_oficial}: {f.DESCRICAO_MODELO.get(modelo_oficial, 'modelo do pipeline de MLOps')}."
        + (f" Nos testes com o passado, ele errou em média {f.brl(float(erro_medio.iloc[0]))}{unidade} neste produto."
           if not erro_medio.empty else "")
    ),
    resultado=resultado, etiquetas=etiquetas_horizonte,
))

# Gráfico: histórico real + previsão oficial + outros modelos, com a data escolhida destacada
st.subheader("Histórico e previsão")
disponiveis = sorted(outros["modelo"].unique())
sugeridos = [m for m in ["Naive", "Chronos2_clima", "ARIMA", "Chronos2"] if m in disponiveis][:3]
c1, c2 = st.columns([3, 2], vertical_alignment="bottom")
comparar = c1.multiselect(
    "Comparar com outros modelos", disponiveis, default=sugeridos,
    format_func=lambda m: f"{m} ({f.DESCRICAO_MODELO.get(m, '')})",
)
janelas = {"3 meses": 91, "6 meses": 182, "1 ano": 365, "2 anos": 730, "Tudo": None}
opcoes_janela = ["3 meses", "6 meses", "1 ano", "Tudo"] if f.diario(cfg) else ["6 meses", "1 ano", "2 anos", "Tudo"]
janela = c2.segmented_control("Histórico no gráfico", opcoes_janela, default=opcoes_janela[1]) or opcoes_janela[1]

dias = janelas[janela]
h = hist if dias is None else hist[hist["ds"] > ultima - pd.Timedelta(days=dias)]
fig = go.Figure()
fig.add_scatter(x=h["ds"], y=h["y"], name="Preço real", mode="lines", line=dict(color=f.REAL, width=2))
for modelo in comparar:
    g = outros[outros["modelo"] == modelo]
    fig.add_scatter(
        x=[ultima, *g["ds"]], y=[ultimo_preco, *g["yhat"]], name=modelo, mode="lines+markers",
        line=dict(color=f.cor(modelo), width=1.6, dash="dot"), marker=dict(size=5), opacity=0.85,
    )
fig.add_scatter(
    x=[ultima, *oficial["ds"]], y=[ultimo_preco, *oficial["yhat"]], name=f"Previsão oficial ({modelo_oficial})",
    mode="lines+markers", line=dict(color=f.FOLHA, width=3, dash="dash"), marker=dict(size=6),
)
fig.add_scatter(
    x=[data_alvo], y=[previsto], name=f"Data escolhida ({f.data(data_alvo)})", mode="markers",
    marker=dict(size=16, color=f.FOLHA, line=dict(color="white", width=2), symbol="diamond"),
)
# Rótulos das linhas em alturas diferentes, para não se sobreporem quando as datas são próximas.
for x, texto, cor, acima in [(ultima, "último dado", f.SUAVE, 0), (data_alvo, "data escolhida", f.FOLHA, 15)]:
    fig.add_shape(type="line", x0=x, x1=x, y0=0, y1=1, yref="paper", line=dict(color=cor, width=1, dash="dot"))
    fig.add_annotation(x=x, y=1, yref="paper", text=texto, showarrow=False, xanchor="right", yanchor="bottom",
                       yshift=acima, font=dict(size=11, color=cor))
fig.update_yaxes(tickprefix="R$ ", separatethousands=True)
f.layout_grafico(fig, altura=460)
fig.update_layout(margin_t=48)
st.plotly_chart(fig, width="stretch")
st.caption(
    f"Gráfico de {f.nome_produto(produto)} na {f.CEASAS.get(ceasa, ceasa)}. Linha cheia: preço real. Tracejado verde: "
    "previsão oficial, feita pelo modelo em produção; o losango marca a data escolhida. Pontilhadas: o que os "
    "outros modelos preveem."
)

# Tabela dos próximos dias, recolhida para não pesar na página
with st.expander("Ver a previsão dia a dia em tabela" if f.diario(cfg) else "Ver as próximas semanas em tabela"):
    tabela = p.pivot(index=["horizonte", "ds"], columns="modelo", values="yhat")
    colunas = [modelo_oficial, *[m for m in comparar if m != modelo_oficial]]
    tabela = tabela[colunas].rename(columns={modelo_oficial: f"{modelo_oficial} (oficial)"})
    tabela.index = [
        f"{f.data(ds)} (+{f.rotulo_horizonte(hz, cfg)})" + ("  ◀ escolhida" if ds == data_alvo else "")
        for hz, ds in tabela.index
    ]
    st.dataframe(tabela.map(f.brl), width="stretch")
    if tabela.isna().any().any():
        st.caption("— = o modelo não prevê essa data (os LightGBM diretos só preveem 3, 7 e 14 dias à frente).")

# Mesmo produto em todas as CEASAs (preço por kg é comparável)
if silver:
    st.subheader(f"{f.nome_produto(produto)} nas outras CEASAs")
    prev_produto = prev[(prev["produto"] == produto) & prev["e_campeao"]]
    fig2 = go.Figure()
    for c in [c for c in f.CEASAS if c in set(todas["ceasa"])]:
        g = todas[todas["ceasa"] == c]
        fig2.add_scatter(x=g["ds"], y=g["y"], name=c, mode="lines",
                         line=dict(color=f.CORES_CEASA[c], width=2.6 if c == ceasa else 1.4), legendgroup=c)
        pc = prev_produto[prev_produto["ceasa"] == c].sort_values("ds")
        if not pc.empty and not g.empty:
            fig2.add_scatter(x=[g["ds"].iloc[-1], *pc["ds"]], y=[g["y"].iloc[-1], *pc["yhat"]], name=f"{c} previsto",
                             mode="lines", line=dict(color=f.CORES_CEASA[c], width=1.4, dash="dash"),
                             legendgroup=c, showlegend=False)
    fig2.update_yaxes(tickprefix="R$ ", title="R$/kg")
    f.layout_grafico(fig2, altura=380)
    st.plotly_chart(fig2, width="stretch")
    st.caption("Preço por kg nos últimos 6 meses em cada CEASA; o tracejado é a previsão oficial de cada uma.")

# Maiores variações previstas entre todas as séries, no mesmo horizonte da data escolhida. O horizonte
# é o de uma série atualizada, então as CEASAs atrasadas (horizontes bem maiores) ficam de fora.
h_rank = h_alvo - desloc
st.subheader(f"Maiores variações previstas em {f.rotulo_horizonte(h_rank, cfg)}")
opcoes_rank = ["Oficial", *[m for m in sugeridos if m != modelo_oficial]]
# Com o Naive em produção a previsão oficial é sempre "sem variação"; abre no melhor modelo alternativo.
padrao_rank = opcoes_rank[1] if modelo_oficial == "Naive" and len(opcoes_rank) > 1 else "Oficial"
modelo_rank = st.segmented_control("Segundo o modelo", opcoes_rank, default=padrao_rank) or "Oficial"

alvo = prev[prev["horizonte"] == h_rank]
alvo = alvo[alvo["e_campeao"]] if modelo_rank == "Oficial" else alvo[alvo["modelo"] == modelo_rank]
var = alvo.merge(dados.ultimos_precos(prev, cfg), on="unique_id")
var["variacao"] = var["yhat"] / var["y"] - 1
var["Produto"] = var["produto"].map(f.nome_produto)
var = var.rename(columns={"ceasa": "CEASA", "y": "Preço atual", "yhat": "Previsto"})
var = var[["Produto", "CEASA", "Preço atual", "Previsto", "variacao"]]

if var.empty:
    st.info(f"O modelo {modelo_rank} não prevê {f.rotulo_horizonte(h_rank, cfg)} à frente. Escolha outra data ou outro modelo.")
elif var["variacao"].abs().max() < 1e-9:
    st.info(
        f"O modelo {modelo_rank if modelo_rank != 'Oficial' else modelo_oficial} repete o último preço: ele não "
        "prevê variações. Escolha outro modelo acima para ver para onde os preços estão indo."
    )
else:
    col_alta, col_baixa = st.columns(2)
    config = {
        "Preço atual": st.column_config.NumberColumn(format="R$ %.2f"),
        "Previsto": st.column_config.NumberColumn(format="R$ %.2f"),
        "variacao": st.column_config.NumberColumn("Variação", format="percent"),
    }
    col_alta.markdown("**Maiores altas**")
    col_alta.dataframe(var.nlargest(8, "variacao"), hide_index=True, column_config=config, width="stretch")
    col_baixa.markdown("**Maiores quedas**")
    col_baixa.dataframe(var.nsmallest(8, "variacao"), hide_index=True, column_config=config, width="stretch")

"""Aplicação de visualização do pipeline de previsão de preços das CEASAs.

Rodar localmente:  streamlit run app.py
"""
import streamlit as st

import estilo

st.set_page_config(page_title="Preços CEASA", page_icon=":material/eco:", layout="wide")
estilo.aplicar()

paginas = st.navigation([
    st.Page("paginas/previsoes.py", title="Previsões", icon=":material/trending_up:", default=True),
    st.Page("paginas/tempo_real.py", title="Eventos em tempo real", icon=":material/bolt:"),
    st.Page("paginas/validacao.py", title="O modelo acertou?", icon=":material/fact_check:"),
    st.Page("paginas/modelos.py", title="Comparação de modelos", icon=":material/leaderboard:"),
    st.Page("paginas/bastidores.py", title="Bastidores do MLOps", icon=":material/settings:"),
])

with st.sidebar:
    st.caption(
        "Previsão do preço por kg de hortifrútis nas CEASAs de GO, MG, ES, SC e MS, até 14 dias à frente. "
        "As previsões se atualizam sozinhas sempre que a silver recebe dados novos (Pub/Sub), e os "
        "modelos são reavaliados toda terça-feira pelo pipeline de MLOps no Cloud Run."
    )
    # As consultas ficam 10 minutos em cache; o botão busca no BigQuery o que acabou de chegar.
    if st.button("Atualizar dados", icon=":material/refresh:", width="stretch"):
        st.cache_data.clear()
        st.rerun()

paginas.run()

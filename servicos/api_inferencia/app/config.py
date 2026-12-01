"""Configuração da API, toda por variável de ambiente (com default igual ao implantado)."""
import os
from pathlib import Path

# --- Configuração ---
PROJETO = os.environ.get("CEASA_PROJETO", "pdm-ceasa")
# Desvio máximo (em %) entre o preço do evento e a previsão para o preço ser NORMAL
LIMIAR_PCT = float(os.environ.get("CEASA_LIMIAR_PCT", "15"))
# A previsão muda uma vez por dia; recarregar a cada 30 min é folga suficiente
TTL_CACHE_S = int(os.environ.get("CEASA_TTL_CACHE_S", str(30 * 60)))
# Teto de eventos por chamada de /prever/lote (protege memória e tempo de resposta)
MAX_LOTE = int(os.environ.get("CEASA_MAX_LOTE", "500"))
# SQL da previsão: copiado para a imagem a partir de sql/ (fonte da verdade no repositório)
SQL_PREVISAO = Path(os.environ.get(
    "CEASA_SQL_PREVISAO",
    Path(__file__).resolve().parent.parent / "sql" / "06_previsao_campeao_api.sql",
))

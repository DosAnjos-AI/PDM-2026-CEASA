# Imagem da API de inferência. Contexto de build = raiz do repositório, para copiar o
# SQL de sql/ (fonte da verdade) para dentro da imagem. Ver deploy.sh.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /srv
COPY servicos/api_inferencia/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY servicos/api_inferencia/app ./app
COPY sql/consultas/metricas/06_previsao_campeao_api.sql ./sql/06_previsao_campeao_api.sql

# Usuário sem privilégio
RUN useradd --create-home --uid 1001 api
USER api

# Cloud Run injeta PORT; um worker basta (escala por instância, cache por processo)
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1 --proxy-headers

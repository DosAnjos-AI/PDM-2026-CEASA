# 🔮 API de inferência: classificação de preços CEASA

Cloud Run **Service** (FastAPI) com duas funções sobre as previsões publicadas pelo MLOps:

1. **Classificar eventos.** Chamada pelo Dataflow, compara o preço da cotação com a **previsão do modelo campeão** para a mesma série (CEASA + produto) e dia e devolve **predição, score e classe**, que o Dataflow anexa ao evento.
2. **Servir a previsão de preço.** Chamada pelo `app-precos`, devolve a previsão por série e período, do campeão e dos modelos de comparação.

| | |
|---|---|
| URL | https://api-inferencia-nyyrlqc3nq-uc.a.run.app (privada, só com IAM) |
| Conta de serviço | `api-inferencia`, só com leitura no BigQuery |
| Fonte da previsão | `mlops.previsoes_atuais` (campeão e modelos de comparação), via [`sql/consultas/metricas/06_previsoes_api.sql`](../../sql/consultas/metricas/06_previsoes_api.sql) |

## 📡 Endpoints

| Método | Caminho | O que faz |
|---|---|---|
| `GET` | `/health` | Estado do cache (linhas, séries, período da previsão). Responde 200 quando está pronto e 503 sem previsão carregada. |
| `POST` | `/prever` | Classifica um evento. |
| `POST` | `/prever/lote` | Classifica até 500 eventos numa chamada. **O Dataflow usa este, por eficiência.** |
| `GET` | `/previsao` | Previsão de preço. Filtros: `ceasa` e `produto` (juntos), `inicio`, `fim` e `modelos=campeao\|todos`. Sem série, devolve todas. Série desconhecida recebe **404**. **O `app-precos` usa este.** |
| `GET` | `/series` | Séries com previsão, com o modelo campeão e o período coberto. |
| `GET` | `/docs` | Documentação interativa (OpenAPI). |

### Entrada (evento)

```json
{"evento_id": "e-123", "data": "2026-12-01", "ceasa": "ES", "produto": "cenoura", "preco_comum": 4.55}
```

Campos extras são aceitos e ignorados, então o payload completo do gerador pode ser enviado como está. A UF é convertida para maiúsculas e o produto para minúsculas. Um evento inválido (preço ≤ 0, data inválida, UF fora do formato) recebe **422**.

### Saída (anexada ao evento pelo Dataflow)

```json
{"evento_id": "e-123", "unique_id": "ES__cenoura", "preco_comum": 4.551,
 "preco_previsto": 3.251, "desvio_pct": 39.99, "score": 2.666,
 "classe": "ACIMA_DO_ESPERADO", "limiar_pct": 15.0,
 "modelo": "Chronos2", "versao_id": "...", "previsao_gerada_em": "...", "classificado_em": "..."}
```

| Classe | Regra |
|---|---|
| `ACIMA_DO_ESPERADO` | desvio > +15% |
| `NORMAL` | desvio entre −15% e +15% |
| `ABAIXO_DO_ESPERADO` | desvio < −15% |
| `SEM_PREVISAO` | a série não tem previsão no dia. **Não é erro:** o evento segue no pipeline. |

`score = |desvio_pct| / limiar_pct`: acima de 1, o preço está fora do esperado. O limiar é configurável por `CEASA_LIMIAR_PCT`.

## 🧠 Decisões de projeto

- **Consulta à previsão, não execução do modelo a cada evento.** O campeão (Chronos-2) precisa do histórico da série e de bastante memória. A previsão do dia já é gerada pelo job `treino-precos`, e a API só consulta, o que mantém a resposta em milissegundos.
- **Cache em memória com TTL de 30 min.** São cerca de 5.000 linhas (119 séries × 3 modelos × 14 dias). Se o recarregamento falhar, a API mantém a última carga boa. Sem nenhuma carga, responde 503 e não inventa resposta.
- **Endpoint em lote** para o Dataflow fazer uma chamada HTTP a cada várias mensagens.
- **Serviço privado (IAM).** Só o Airflow (`airflow-orquestrador`), o Dataflow (`dataflow-streaming`) e o app (`app-precos`) têm `run.invoker`.
- **Uma fonte para a previsão.** O app consulta a API em vez de ler o BigQuery direto. Quem consome a previsão não precisa conhecer as tabelas do MLOps nem a regra do campeão.
- **Latência medida** no cabeçalho `Server-Timing` de toda resposta.

## 📈 Desempenho medido (01/12/2026)

| Medida | Valor |
|---|---|
| Processamento de 1 evento dentro da API | p50 1,6 ms, p95 2,0 ms |
| Lote de 100 eventos dentro da API | 5,6 ms |
| Ida e volta da VM do Airflow (us-central1) até `/health`, com token | 90 ms |
| Ida e volta de um notebook no Brasil até `/prever` | p50 ~350 ms (é quase tudo rede) |

## 🛠️ Desenvolvimento e deploy

```bash
# testes (27), a partir desta pasta
pip install -r requirements-dev.txt && pytest -q

# deploy (idempotente), a partir da raiz do repositório
bash servicos/api_inferencia/deploy.sh

# chamada manual
URL=https://api-inferencia-nyyrlqc3nq-uc.a.run.app
curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" -H "Content-Type: application/json" \
  -X POST $URL/prever -d '{"evento_id":"t1","data":"2026-12-01","ceasa":"ES","produto":"cenoura","preco_comum":4.55}'
curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" "$URL/previsao?ceasa=ES&produto=cenoura"
```

O build usa a raiz do repositório como contexto, para copiar o SQL de `sql/` para a imagem. O arquivo `.gcloudignore-build` limita o upload ao necessário.

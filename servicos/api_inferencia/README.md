# 🔮 API de inferência: classificação de preços CEASA

Cloud Run **Service** (FastAPI) chamado pelo pipeline de streaming (Dataflow) a cada evento. A API compara o preço da cotação com a **previsão do modelo campeão** para a mesma série (CEASA + produto) e dia, e devolve **predição, score e classe**, que o Dataflow anexa ao evento.

| | |
|---|---|
| URL | https://api-inferencia-nyyrlqc3nq-uc.a.run.app (privada, só com IAM) |
| Conta de serviço | `api-inferencia`, só com leitura no BigQuery |
| Fonte da previsão | `mlops.previsoes_atuais`, via [`sql/consultas/metricas/06_previsao_campeao_api.sql`](../../sql/consultas/metricas/06_previsao_campeao_api.sql) |

## 📡 Endpoints

| Método | Caminho | O que faz |
|---|---|---|
| `GET` | `/health` | Estado do cache (linhas, séries, período da previsão). Responde 200 quando está pronto e 503 sem previsão carregada. |
| `POST` | `/prever` | Classifica um evento. |
| `POST` | `/prever/lote` | Classifica até 500 eventos numa chamada. **O Dataflow usa este, por eficiência.** |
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
- **Cache em memória com TTL de 30 min.** São cerca de 1.700 linhas. Se o recarregamento falhar, a API mantém a última carga boa. Sem nenhuma carga, responde 503 e não inventa resposta.
- **Endpoint em lote** para o Dataflow fazer uma chamada HTTP a cada várias mensagens.
- **Serviço privado (IAM).** Só o Airflow (`airflow-orquestrador`) e o Dataflow têm `run.invoker`.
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
# testes (18), a partir desta pasta
pip install -r requirements-dev.txt && pytest -q

# deploy (idempotente), a partir da raiz do repositório
bash servicos/api_inferencia/deploy.sh

# chamada manual
URL=https://api-inferencia-nyyrlqc3nq-uc.a.run.app
curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" -H "Content-Type: application/json" \
  -X POST $URL/prever -d '{"evento_id":"t1","data":"2026-12-01","ceasa":"ES","produto":"cenoura","preco_comum":4.55}'
```

O build usa a raiz do repositório como contexto, para copiar o SQL de `sql/` para a imagem. O arquivo `.gcloudignore-build` limita o upload ao necessário.

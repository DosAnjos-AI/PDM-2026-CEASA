# ⚡ Pipeline de streaming (Apache Beam / Dataflow)

Lê cotações do Pub/Sub, classifica cada uma na **API de inferência** (Cloud Run) e grava o evento **enriquecido** no BigQuery. Esse é o fluxo de tempo real do trabalho final.

```
Pub/Sub cotacoes-eventos ─► validação ─► janela 10 s + lotes de até 100 ─► POST /prever/lote (api-inferencia)
                                │                                              │
                                ▼ inválido                                     ▼ resultado anexado ao evento
                     silver.cotacoes_rejeitadas  ◄── falha de API ou BigQuery ── silver.cotacoes_enriquecidas
                                                                                ▼
                                                                    gold.alertas_preco_diario (view)
```

| | |
|---|---|
| Job | `cotacoes-streaming` (Dataflow, us-central1, Streaming Engine, 1 worker e2-standard-2) |
| Entrada | Assinatura `cotacoes-eventos-dataflow` do tópico `cotacoes-eventos` |
| Saída | `silver.cotacoes_enriquecidas`; falhas em `silver.cotacoes_rejeitadas` |
| Conta | `dataflow-streaming`: worker do Dataflow, leitura da assinatura, escrita **só** nas 2 tabelas e `run.invoker` na API |
| Versões | Apache Beam 2.77.0, Python 3.12 (o mesmo do worker) |

## 🔁 O que acontece com cada evento

1. **Validação.** JSON e campos obrigatórios (`evento_id`, `data`, `ceasa`, `produto`, `preco_comum` > 0). A UF vira maiúscula e o produto, minúsculo. O que for inválido vai para a dead letter com o motivo.
2. **Janela e lote.** Janela fixa de 10 s e `GroupIntoBatches` de até 100 eventos ou 5 s de espera. Assim a pipeline faz **uma chamada HTTP por lote**, e não uma por evento.
3. **Chamada à API.** `POST /prever/lote` com **token de identidade** da conta do worker (a API é privada), timeout de 10 s e **4 tentativas com espera exponencial**. Um 4xx de conteúdo não é repetido: o lote é reenviado evento a evento para isolar o problemático.
4. **Enriquecimento.** Anexa `preco_previsto`, `desvio_pct`, `score`, `classe`, `modelo` e `versao_id`, mais `processado_em`, `latencia_ms` (da publicação no Pub/Sub até ali) e `latencia_api_ms`.
5. **Gravação.** Streaming inserts no BigQuery. Linha recusada também vai para a dead letter.

**Nada se perde em silêncio.** Cada evento termina enriquecido **ou** rejeitado, com a etapa e o motivo. Como o Pub/Sub entrega pelo menos uma vez, a deduplicação por `evento_id` acontece na leitura (gold e app).

Métricas Beam visíveis no console do Dataflow: `eventos_validos`, `eventos_invalidos`, `lotes_enviados`, `retentativas_api`, `eventos_enriquecidos`, `eventos_rejeitados_api`, `latencia_api_ms` e `tamanho_lote`.

## ▶️ Como rodar

```bash
# uma vez: infraestrutura (idempotente): tópico, assinatura, bucket, conta, tabelas e permissões
bash pipelines/streaming/infra.sh

# ambiente local (Python 3.12) e credencial para submeter o job
python3.12 -m venv .venv-beam && .venv-beam/bin/pip install -r pipelines/streaming/requirements.txt
gcloud auth application-default login

# subir (cerca de 5 min até o worker processar), acompanhar e parar
PYTHON=.venv-beam/bin/python bash pipelines/streaming/executar.sh iniciar
bash pipelines/streaming/executar.sh status
bash pipelines/streaming/executar.sh parar      # drain: termina o que está em voo e para
```

**Custo:** com o job ligado, cerca de US$ 2–3 por dia. Ligue para testar e apresentar e drene depois.

Para gerar eventos e conferir o resultado, use a DAG **`streaming_ponta_a_ponta`** do Airflow ([`orquestracao/airflow`](../../orquestracao/airflow)). Pela CLI:

```bash
bq query --use_legacy_sql=false < sql/consultas/silver/28_cotacoes_enriquecidas_check.sql
```

## 🧪 Testes

```bash
cd pipelines/streaming && pip install -r requirements-dev.txt && pytest -q   # 6 testes
```

Os testes rodam o **grafo real** no DirectRunner contra uma API falsa local:
- enriquecimento e classificação;
- 25 eventos geram 3 chamadas à API, não 25;
- dead letter para evento inválido;
- normalização de UF e produto;
- API fora do ar: os eventos são rejeitados com motivo, sem se perderem, depois das retentativas;
- recusa do BigQuery.

## 📈 Medido em 01/12/2026

| Medida | Valor |
|---|---|
| Eventos publicados → enriquecidos | 150 → 150 (0 rejeitados, 0 duplicatas) |
| Latência publicação → BigQuery (job aquecido) | p50 5,6 s, p95 7,1 s. O piso vem da janela de 10 s, uma escolha a favor da eficiência. |
| Chamada HTTP à API (lote) | p50 21 ms |
| Anomalias injetadas detectadas pela API | 39/40 |

SQL relacionado:
- [`silver/16_cotacoes_enriquecidas.sql`](../../sql/construir_tabelas/silver/16_cotacoes_enriquecidas.sql)
- [`silver/17_cotacoes_rejeitadas.sql`](../../sql/construir_tabelas/silver/17_cotacoes_rejeitadas.sql)
- [`gold/07_alertas_preco_diario.sql`](../../sql/construir_tabelas/gold/07_alertas_preco_diario.sql)
- conferências [`28`](../../sql/consultas/silver/28_cotacoes_enriquecidas_check.sql) e [`29`](../../sql/consultas/silver/29_lote_streaming_check.sql)

# PDM-2026-CEASA

Disciplina **PDM_BIA (Processamento de Dados Massivos)**. Pipeline de dados, MLOps e
inferência em tempo real sobre as cotações de hortifrúti de 5 CEASAs (GO, SC, MS, MG e ES),
inteiramente no Google Cloud Platform e orquestrado por Apache Airflow.

> 📌 **Trabalho Final:** solução de ponta a ponta integrando **Batch** (Trabalho 1),
> **Streaming** (Trabalho 2), **ML Serving** (API no Cloud Run) e **Orquestração** (Airflow).
> As seções a partir de [Arquitetura (Trabalho 1)](#arquitetura-trabalho-1) documentam a base batch e medallion.

## 🏗️ Arquitetura de ponta a ponta

```mermaid
flowchart LR
    subgraph ORQ["🛫 Orquestração: Airflow (VM airflow-ceasa)"]
        DAGB["clima_diario · ceasa_ingestao_diaria<br/>mlops_treino_semanal"]
        DAGS["saude_servicos (15 min)"]
        DAGT["streaming_ponta_a_ponta<br/>gerador_eventos"]
    end

    subgraph BATCH["1 · Batch"]
        SITES["Sites das 5 CEASAs"] --> JC["Job ciclo-ceasa"]
        OM["Open-Meteo"] --> JCL["Job clima-diario"]
        JC --> BR[("BRONZE")]
        JCL --> BR
    end

    subgraph EVT["2 · Eventos + camadas"]
        BR -- log sink → Pub/Sub → Eventarc --> WF["Workflow verificador"]
        WF --> JPO["Job prata/ouro"]
        JPO --> SI[("SILVER")] --> GO[("GOLD")]
    end

    subgraph ML["3 · MLOps"]
        SI -- log sink → Pub/Sub → Eventarc --> JT["Job treino-precos<br/>(prever · treinar + campeão)"]
        JT --> PV[("mlops.previsoes")]
    end

    subgraph RT["4 · Tempo real"]
        PS["Pub/Sub<br/>cotacoes-eventos"] --> DF["Dataflow<br/>cotacoes-streaming"]
        DF -- "POST /prever/lote" --> API["api-inferencia<br/>(FastAPI · Cloud Run)"]
        API -. "previsão do campeão" .- PV
        DF --> SE[("silver.cotacoes_enriquecidas")]
        DF --> RJ[("silver.cotacoes_rejeitadas")]
        SE --> AL[("gold.alertas_preco_diario")]
    end

    APP["app-precos (Streamlit)<br/>Previsões · Eventos em tempo real"]
    API -- "GET /previsao" --> APP
    SE -. "página de tempo real" .-> APP

    DAGB -. dispara .-> JC & JCL & JPO & JT
    DAGT -. publica .-> PS
    DAGS -. vigia .-> API & APP & JT & SI
```

Fluxograma completo com o estado de cada peça: [`docs/arquitetura/fluxograma_pipeline.png`](docs/arquitetura/fluxograma_pipeline.png).

| Bloco | Peças no GCP | Código |
|---|---|---|
| **Batch** | Cloud Run Jobs `ciclo-ceasa`, `clima-diario`; BigQuery `bronze` | [`ingestao/`](ingestao), [`entrypoint.sh`](entrypoint.sh) |
| **Eventos + medallion** | Log sink, Pub/Sub (+ DLQ), Eventarc, Cloud Workflows, job de prata/ouro; `silver`, `gold` | [`pipelines/`](pipelines), [`sql/`](sql) |
| **MLOps** | Job `treino-precos` (champion–challenger, Chronos-2), `mlops.*` | [`mlops/`](mlops) |
| **ML Serving** | Cloud Run Service `api-inferencia` (privado, IAM): classifica eventos (`POST /prever/lote`) e serve a previsão de preço (`GET /previsao`, `GET /series`) | [`servicos/api_inferencia/`](servicos/api_inferencia) |
| **Frontend** | Cloud Run Service `app-precos` (Streamlit): previsões **vindas da API** e página **Eventos em tempo real** (resultado do streaming) | [`app/`](app) |
| **Streaming** | Pub/Sub `cotacoes-eventos`, Dataflow `cotacoes-streaming` (Apache Beam) | [`pipelines/streaming/`](pipelines/streaming) |
| **Orquestração** | Airflow 2.10 na VM `airflow-ceasa`, 6 DAGs | [`orquestracao/airflow/`](orquestracao/airflow) |
| **Alertas** | Cloud Monitoring (4 políticas) + `saude_servicos` | [`mlops/infra/alertas.py`](mlops/infra/alertas.py) |

### ⚡ Fluxo de tempo real enriquecido

1. A DAG **`streaming_ponta_a_ponta`** confere a API e o job do Dataflow e publica N cotações do dia no Pub/Sub. Parte delas tem o preço distorcido de propósito (`anomalia_injetada`).
2. O **Dataflow** valida o evento, agrupa em janelas de 10 s e lotes de até 100 e chama **`POST /prever/lote`**, com token de identidade, timeout e retentativa exponencial.
3. A **API** compara o preço com a previsão do modelo campeão para a mesma série e dia e devolve `preco_previsto`, `desvio_pct`, `score` e `classe` (`ACIMA_DO_ESPERADO`, `NORMAL`, `ABAIXO_DO_ESPERADO` ou `SEM_PREVISAO`).
4. O resultado é **anexado ao evento** e gravado em `silver.cotacoes_enriquecidas`. Toda falha vai para `silver.cotacoes_rejeitadas` com o motivo. A view `gold.alertas_preco_diario` resume os alertas por CEASA e produto.
5. A DAG espera os eventos chegarem e **confere**: faltantes, rejeitados e detecção das anomalias.
6. A página **Eventos em tempo real** do `app-precos` mostra os eventos classificados segundos depois, atualizando a cada 5 s.

Documentação do pipeline: [`pipelines/streaming/README.md`](pipelines/streaming/README.md).

### 📈 Desempenho medido (01/12/2026)

| Medida | Valor |
|---|---|
| Eventos publicados → enriquecidos | 150 → 150 (0 rejeitados, 0 duplicatas) |
| Latência publicação → BigQuery (job aquecido) | p50 5,6 s, p95 7,1 s. O piso vem da janela de 10 s, que existe por eficiência. |
| Chamada HTTP à API (lote) | p50 21 ms |
| Processamento dentro da API | 1,6 ms por evento; lote de 100 em 5,6 ms |
| Anomalias injetadas detectadas | 13/13 na execução da DAG (39/40 no total) |
| DAG `streaming_ponta_a_ponta` do disparo ao fim | 44 s |

### 🧭 Decisões de projeto

- **Airflow numa VM** (e2-medium + Docker Compose, LocalExecutor), seguindo o padrão recomendado na disciplina. Entrega a mesma orquestração do Cloud Composer por cerca de 10× menos, e as DAGs migrariam sem reescrita.
- **Eventos por Eventarc, horários pelo Airflow.** O que reage a dado novo é serverless e imediato; o Airflow cuida do agendamento, da conferência e da vigilância, sem ficar no caminho de cada evento.
- **Uma API para a previsão.** A `api-inferencia` classifica os eventos do streaming e também **serve a previsão de preço** ao app (`GET /previsao`). Quem consome não precisa conhecer as tabelas do MLOps nem a regra do campeão. Se a API cair, o app lê a mesma view no BigQuery e não sai do ar.
- **A API consulta a previsão em vez de rodar o modelo a cada evento.** O Chronos-2 é pesado; a previsão diária já existe, então a resposta fica em milissegundos.
- **Chamadas em lote**: uma requisição HTTP para cada várias mensagens.
- **Nada se perde em silêncio**: dead letter com o motivo, deduplicação por `evento_id` na gold e uma trava contra disparo fora de hora nas DAGs.
- **Menor privilégio**: uma conta de serviço por componente, a API privada e o painel do Airflow acessível só por túnel IAP.

### ▶️ Como demonstrar

```bash
# 1. subir o streaming (~5 min até o worker ficar pronto)
bash pipelines/streaming/executar.sh iniciar
# 2. no Airflow (túnel IAP: ver orquestracao/airflow/README.md), disparar streaming_ponta_a_ponta
# 3. ver os eventos chegando: app-precos -> "Eventos em tempo real"
#    https://app-precos-nyyrlqc3nq-uc.a.run.app
#    ou conferir no BigQuery
bq query --use_legacy_sql=false < sql/consultas/silver/28_cotacoes_enriquecidas_check.sql
# 4. desligar
bash pipelines/streaming/executar.sh parar
```

### 🌿 Branches

O `master` é a versão integrada, a que está no ar. Cada função é desenvolvida na sua branch e chega ao `master` por pull request:

| Branch | Função |
|---|---|
| `coleta-outras-ceasas` | Coleta das 5 CEASAs |
| `dosAnjos` | Camadas prata/ouro, clima e cadeia por evento |
| `mlops-previsao-precos` | Treino, campeão, inferência diária e app |
| `api-inferencia` | API de inferência |
| `streaming-dataflow` | Pipeline de streaming |
| `orquestracao-airflow` | Airflow e DAGs |

---

## Arquitetura (Trabalho 1)

Arquitetura em camadas (medallion), com dois conjuntos auxiliares para
comparação:

| Camada/conjunto | O que é | Por que existe |
|---|---|---|
| **Bronze** | Dado carregado como veio do CSV histórico, sem nenhum tratamento | Preserva a fonte original intacta e serve de piso de comparação: mostra o que um modelo aprende sem limpeza nenhuma |
| **Silver** | Dado tratado: deduplicado, normalizado, filtrado por densidade de produto, com preço coerente e sem outlier | É o dado "pronto para uso" no grão diário — a camada onde a maior parte do valor de engenharia de dados foi investida |
| **Gold** | Dado agregado por período (semana ISO e mês), pronto para consumo analítico | Reduz granularidade para uso em relatório/dashboard e para um estilo de previsão diferente (média de período, não preço de um dia) |
| **baseline** | Modelos treinados diretamente sobre a Bronze crua | Ponto de referência: mede quanto do desempenho de um modelo vem só do algoritmo, sem nenhuma limpeza |
| **metricas** | Tabela única que consolida a avaliação dos 12 modelos (bronze, silver e gold) | Permite comparar cru vs. tratado vs. agregado num único SELECT |

## Dados

Cotações da CEASA-GO, **2010-01-04 a 2026-08-28**:

| Camada | Linhas |
|---|---|
| Bronze (`pdm-ceasa.bronze.cotacoes`) | 412.661 |
| Silver (`pdm-ceasa.silver.cotacoes`) | 296.545 |
| Produtos após filtragem de densidade (Silver) | 141 |

O CSV de origem é local (fora deste repositório e do versionamento) e sobe
para o bucket do projeto via `ingestao/upload_historico.sh` antes da carga na
Bronze. As últimas datas do arquivo completo foram separadas antes da
ingestão para um recorte de demonstração, também fora do repositório e do
BigQuery — ver `docs/bronze/bronze.md`.

## Estrutura de pastas

```
sql/
  construir_tabelas/
    bronze/       carga da Bronze (LOAD DATA OVERWRITE a partir do GCS)
    silver/       as 9 regras de tratamento, em ordem numerada
    gold/         agregação semanal/mensal, perfil de produto, tabelas de treino
    metricas/     consolidação das métricas dos 12 modelos numa única tabela
  modelo/
    bronze/       treino e avaliação dos 3 modelos baseline (sobre a Bronze crua)
    silver/       treino dos 3 modelos sobre o dado tratado
    gold/         treino dos 6 modelos sobre o dado agregado (semanal + mensal)
  consultas/
    bronze/       inferência (ML.PREDICT/ML.FORECAST) dos modelos baseline
    silver/       conferência de cada regra da Silver, avaliação e inferência
    gold/         conferência da Gold, avaliação, GLOBAL_EXPLAIN e inferência
    metricas/     previsões para o recorte de demo e conferência da tabela consolidada
ingestao/
  ceasa_scraper.py      coletor da CEASA-GO (PDFs do site)
  ceasa_extrair.py      extrator da CEASA-GO (PDF -> CSV, com OCR)
  scraping/             coletor + extrator de MS, SC, MG e ES, um por sede
  upload_historico.sh   sobe o CSV histórico para o bucket (GCS, não BigQuery)
  atualizar_clima.py    job diário da bronze de clima (Open-Meteo -> bronze.clima_historico)
  Dockerfile, requirements.txt   imagem do Cloud Run Job clima-diario
pipelines/
  atualizar_prata_ouro.sh   cadeia diária silver/gold (5 estados + clima) com conferência por etapa
  Dockerfile, cloudbuild.yaml   imagem do Cloud Run Job atualizar-prata-ouro-diario
scripts/
  metricas_demo*.py     calcula o bloco de métricas de demo em Python (lê o recorte local)
docs/
  ingestao/             como rodar: projeto GCP, Cloud Run Job, Scheduler e execução manual
  coleta/               os sites, formatos e cuidados de cada CEASA
  bronze/, modelos/     documentação técnica de referência
entrypoint.sh           o ciclo de ingestão inteiro (coleta, extração, upload e BigQuery)
Dockerfile              imagem do ciclo, executada como Cloud Run Job
mlops/                  pipeline de MLOps (treino, campeão, inferência) e infra de eventos/alertas
app/                    aplicação Streamlit (app-precos)
servicos/api_inferencia/  API REST de inferência (FastAPI, Cloud Run Service)
pipelines/streaming/    pipeline Apache Beam (Dataflow): Pub/Sub -> API -> BigQuery
orquestracao/airflow/   Airflow (docker compose) e as DAGs
docs/arquitetura/       fluxograma da solução
```

> Nota: `sql/consultas/bronze/` tem dois arquivos `05_` (`05_clima_historico_check.sql` e
> `05_ceasa_check.sql`), vindos de branches paralelas. Eles foram mantidos porque os jobs
> referenciam esses nomes.

## O que faz cada arquivo

### `sql/construir_tabelas/bronze/`

| Arquivo | O que faz |
|---|---|
| `01_bronze.sql` | `LOAD DATA OVERWRITE` de `pdm-ceasa.bronze.cotacoes` a partir de `gs://pdm-ceasa-dados/raw/*.csv`. 17 colunas, todas nullable; `codigo` fica STRING para preservar zero à esquerda; preços e pesos ficam NUMERIC. Sem tolerância a linha inválida. |
| `02_ceasa_go.sql` a `06_ceasa_es.sql` | Uma tabela por sede (`bronze.ceasa_go`, `_ms`, `_sc`, `_mg`, `_es`): carrega o CSV da sede em `bronze.stg_ceasa_<uf>`, compara a impressão digital (hash) de cada boletim com a da tabela e aplica um `MERGE` só nos boletins novos ou alterados. Cria a tabela se não existir. |
| `07_manifesto_brutos.sql` | `LOAD DATA OVERWRITE` de `bronze.manifesto_brutos`: a lista de todo arquivo bruto do bucket, para a conferência de duas vias. |

Todos recebem o bucket por parâmetro (`--parameter='bucket:STRING:gs://<bucket>'`).

### `sql/construir_tabelas/silver/`

| Arquivo | Regra | O que faz |
|---|---|---|
| `01_deduplicacao.sql` | R1+R2 | Remove duplicata idêntica nas 17 colunas da Bronze (R1); depois remove duplicata ignorando `arquivo`/`layout` (R2) |
| `02_normalizacao.sql` | R3+R4 | Descarta `categoria` e `codigo`; normaliza `grupo`/`produto`/`embalagem` (trim, colapsa espaço, remove acento, minúsculo, espaço→`_`); converte peso e preços para FLOAT64 |
| `03_selecao_produtos.sql` | R5 | Filtro de densidade de produto em duas janelas (série 2017+ e série completa), em cadeia |
| `04_coerencia_preco.sql` | R6 | Descarta linha com base de cálculo inválida ou `preco_kg` incoerente com `preco_comum/qtd_kg` |
| `05_outliers.sql` | R7 | Remove outlier de `preco_kg` por (produto, classe, ano) via IQR |
| `06_de_para_produtos.sql` | R8 | Unifica 8 pares de grafia divergente de nome de produto |
| `07_silver_cotacoes.sql` | R9 | Mantém só classe 1 e 2; materializa `pdm-ceasa.silver.cotacoes`, tabela final da camada |
| `08_dados_treino.sql` | — | Monta `silver.dados_treino`: alvo (D+7) e 5 lags (7/14/30/365/730 dias) por (produto, classe), sem vazamento |

### `sql/construir_tabelas/gold/`

| Arquivo | O que faz |
|---|---|
| `01_analitica_semanal.sql` | Agrega a Silver por (produto, classe, semana ISO); interpola vão curto (≤4 semanas), mantém vão médio como buraco real, corta bloco antes de vão longo (>26 semanas) |
| `02_analitica_mensal.sql` | Mesma lógica em base mensal (vão curto ≤2 meses, longo >6 meses) |
| `03_perfil_produto.sql` | Uma linha por (produto, classe): médias, data de início/fim, contagens, reaproveitando o corte de bloco da tabela semanal |
| `04_treino_semanal.sql` | Features e alvo semanais (lags de 1/2/4/52/104 semanas) via self-join por igualdade exata de data — a grade tem buracos, então `LAG`/`LEAD` por posição não serve |
| `05_treino_mensal.sql` | Mesma lógica em base mensal (lags de 1/12/24 meses) |

### `sql/construir_tabelas/metricas/`

| Arquivo | O que faz |
|---|---|
| `01_comparacao_modelos.sql` | Cria o dataset `metricas` e a tabela `comparacao_modelos`; popula as 6 linhas bronze/silver via `ML.EVALUATE` sobre a partição de teste; bloco de demo começa `NULL` |
| `02_amplia_comparacao_modelos_gold.sql` | Adiciona a coluna `granularidade`, marca as 6 linhas originais como `'diario'` e insere as 6 linhas gold (semanal/mensal), totalizando 12 |

### `sql/modelo/bronze/` (baseline — treina sobre a Bronze crua)

| Arquivo | O que faz |
|---|---|
| `01_baseline_dados_treino.sql` | Monta `baseline.dados_treino`: alvo D+7 por (produto, classe), features = só produto/classe/mês/dia da semana, sem nenhum preço |
| `02_baseline_treino_linear.sql` | `CREATE OR REPLACE MODEL baseline.modelo_regressao_linear` (LINEAR_REG) |
| `03_baseline_treino_arvore.sql` | `CREATE OR REPLACE MODEL baseline.modelo_regressao_arvore` (BOOSTED_TREE_REGRESSOR), mesmo vetor da linear |
| `04_baseline_treino_arima.sql` | `CREATE OR REPLACE MODEL baseline.modelo_serie_arima` (ARIMA_PLUS, horizon=4 pregões, sem split) |
| `05_baseline_avaliacao.sql` | Avalia linear e árvore via `ML.EVALUATE` na partição de teste; grava ARIMA como `sem_particao_teste` |

### `sql/modelo/silver/` (treina sobre o dado tratado)

| Arquivo | O que faz |
|---|---|
| `01_modelo_regressao_linear.sql` | `CREATE OR REPLACE MODEL silver.modelo_regressao_linear` (LINEAR_REG elastic net, L1=L2=1.0), vetor com 5 lags |
| `02_modelo_regressao_arvore.sql` | `CREATE OR REPLACE MODEL silver.modelo_regressao_arvore` (BOOSTED_TREE_REGRESSOR), vetor idêntico ao linear |
| `03_modelo_serie_arima.sql` | `CREATE OR REPLACE MODEL silver.modelo_serie_arima` (ARIMA_PLUS, horizon=60 pregões, `AUTO_FREQUENCY`, feriado BR) |

### `sql/modelo/gold/` (treina sobre o dado agregado)

| Arquivo | O que faz |
|---|---|
| `01_modelo_regressao_linear_semanal.sql` | LINEAR_REG elastic net sobre `gold.treino_semanal` |
| `02_modelo_regressao_linear_mensal.sql` | LINEAR_REG elastic net sobre `gold.treino_mensal` |
| `03_modelo_regressao_arvore_semanal.sql` | BOOSTED_TREE_REGRESSOR, vetor semanal idêntico ao linear |
| `04_modelo_regressao_arvore_mensal.sql` | BOOSTED_TREE_REGRESSOR, vetor mensal idêntico ao linear |
| `05_modelo_serie_arima_semanal.sql` | ARIMA_PLUS sobre `gold.analitica_semanal`, horizon=90 semanas |
| `06_modelo_serie_arima_mensal.sql` | ARIMA_PLUS sobre `gold.analitica_mensal`, horizon=24 meses |

### `sql/consultas/bronze/`

| Arquivo | O que faz |
|---|---|
| `01_bronze_check.sql` | Contagem total, faixa de data, produtos/classes distintos, amostra de 5 linhas |
| `02_inferencia_regressao_linear.sql` | `ML.PREDICT` do modelo baseline linear para um (produto, classe, data) parametrizável |
| `03_inferencia_regressao_arvore.sql` | Idem para o modelo baseline de árvore |
| `04_inferencia_serie_arima.sql` | `ML.FORECAST` do ARIMA baseline (horizon=4, replicado explicitamente) |
| `05_clima_historico_check.sql` | Conferência de `bronze.clima_historico` após o job de clima: contagem por estado/fonte, chaves duplicadas, continuidade do calendário, nulos, faixa de valores, prova de que não há previsão em data já observada |
| `05_ceasa_check.sql` | Conferência das tabelas por sede: tamanho e nulos, prova do `MERGE` e conferência de duas vias entre o bucket e o BigQuery |
| `06_boletins_carregados.sql` | Lista os boletins já presentes em cada `bronze.ceasa_<uf>`; usada pelo `entrypoint.sh` para extrair só o que falta |

### `sql/consultas/silver/`

| Arquivo | O que faz |
|---|---|
| `01_deduplicacao_check.sql` | Contagem antes/depois de R1 e R2 |
| `02_normalizacao_check.sql` | Distintos por coluna normalizada e checagem de nulo novo introduzido pelo CAST |
| `03_selecao_produtos_check.sql` | Contagem de produtos em cada corte da cadeia de densidade |
| `04_coerencia_preco_check.sql` | Decomposição do motivo de descarte da R6 |
| `05_outliers_check.sql` | Total antes/depois da R7 |
| `06_de_para_check.sql` | Total antes/depois da R8 e ausência de conflito de chave |
| `07_silver_check.sql` | Conferência obrigatória da camada: contagens, classes, faixa de data, chaves duplicadas, preço inválido |
| `08_dados_treino_check.sql` | Recalcula alvo e lags de forma independente para provar `silver.dados_treino` |
| `09_avaliacao_regressao_linear.sql` | `ML.EVALUATE` do modelo linear na partição de teste + comparação com o baseline |
| `10_erro_por_produto.sql` | MAE e erro percentual médio por produto (linear) |
| `11_avaliacao_regressao_arvore.sql` | `ML.EVALUATE` da árvore + `ML.GLOBAL_EXPLAIN` |
| `12_erro_por_produto_arvore.sql` | MAE e erro percentual médio por produto (árvore) |
| `13_avaliacao_serie_arima.sql` | `ML.ARIMA_EVALUATE`: ordem (p,d,q), AIC e sazonalidade por série |
| `14_forecast_serie_arima.sql` | `ML.FORECAST` (horizon=60) e cobertura real por série até 2026-09-04 |
| `15_inferencia_regressao_linear.sql` | `ML.PREDICT` parametrizável (produto/classe/data) do modelo linear |
| `16_inferencia_regressao_arvore.sql` | Idem para a árvore |
| `17_inferencia_serie_arima.sql` | `ML.FORECAST` parametrizável do ARIMA da Silver |

### `sql/consultas/gold/`

| Arquivo | O que faz |
|---|---|
| `01_analitica_semanal_check.sql` | Linhas totais/interpoladas, distribuição de `n_pregoes`, maior vão interpolado, prova de que não há interpolação nas pontas |
| `02_analitica_mensal_check.sql` | Mesma conferência em base mensal |
| `03_perfil_produto_check.sql` | Contagem (210), faixa de datas, pares que sofreram corte de bloco |
| `04_treino_semanal_check.sql` | Recontagem independente + prova formal de não vazamento (`lag_1s`) |
| `05_treino_mensal_check.sql` | Mesma prova em base mensal (`lag_1m`) |
| `06_avaliacao_regressao_linear_gold.sql` | `ML.EVALUATE` do linear semanal e mensal |
| `07_erro_por_produto_regressao_linear_gold.sql` | MAE por produto, semanal e mensal (linear) |
| `08_avaliacao_regressao_arvore_gold.sql` | `ML.EVALUATE` da árvore semanal e mensal |
| `09_erro_por_produto_regressao_arvore_gold.sql` | MAE por produto, semanal e mensal (árvore) |
| `10_global_explain_gold.sql` | `ML.GLOBAL_EXPLAIN` dos 4 modelos parametricos (linear/árvore × semanal/mensal) |
| `11_avaliacao_serie_arima_gold.sql` | `ML.ARIMA_EVALUATE` dos dois ARIMA gold, séries avaliadas vs. na fonte |
| `12_forecast_serie_arima_gold.sql` | Data final de previsão por série e cobertura de 2026-09-04 |
| `13_inferencia_regressao_linear.sql` | `ML.PREDICT` parametrizável (semanal e mensal) do linear gold |
| `14_inferencia_regressao_arvore.sql` | Idem para a árvore gold |
| `15_inferencia_serie_arima.sql` | `ML.FORECAST` parametrizável dos dois ARIMA gold |

### `sql/consultas/metricas/`

| Arquivo | O que faz |
|---|---|
| `01_comparacao_modelos_check.sql` | Confere dataset, contagem (6) e conteúdo de `comparacao_modelos` |
| `02_previsoes_demo.sql` | Previsões dos 6 modelos bronze/silver para as 3 datas de demo, formato comum para casamento em Python |
| `03_previsoes_demo_gold.sql` | Mesma lógica para os 6 modelos gold, com granularidade |
| `04_comparacao_modelos_check_gold.sql` | Confere contagem (12) e conteúdo final de `comparacao_modelos` |

### `ingestao/` e `scripts/`

| Arquivo | O que faz |
|---|---|
| `entrypoint.sh` | O ciclo de ingestão: coleta e extrai as cinco sedes, envia os CSVs e o manifesto ao bucket e roda `sql/construir_tabelas/` (Bronze, Silver e Gold). Idempotente; configurado por variáveis de ambiente (ver `docs/ingestao/ingestao.md`) |
| `Dockerfile` | Imagem do ciclo (`google/cloud-sdk:slim` + poppler, tesseract e as bibliotecas Python), executada como Cloud Run Job |
| `ingestao/ceasa_scraper.py`, `ingestao/ceasa_extrair.py` | Coletor e extrator da CEASA-GO (PDF, 5 layouts, OCR) |
| `ingestao/scraping/ceasa_<uf>.py` | Coletor + extrator de MS, SC, MG e ES; `comum.py` e `scriptcase.py` são módulos de apoio |
| `ingestao/upload_historico.sh` | Sobe o CSV histórico local para `gs://pdm-ceasa-dados/raw/`; idempotente; caminho de origem via `ARQUIVO_ORIGEM` (env) com default relativo ao repositório |
| `scripts/metricas_demo.py` | Roda `02_previsoes_demo.sql`, lê o recorte local, casa previsão×observado, calcula MAE/MSE/RMSE e grava via `UPDATE` nas 6 linhas bronze/silver de `comparacao_modelos` |
| `scripts/metricas_demo_gold.py` | Mesma lógica para as 6 linhas gold, casando pela convenção de período (semana/mês contém a data) |
| `ingestao/atualizar_clima.py` | Job diário de `bronze.clima_historico` (detalhes abaixo) |
| `ingestao/Dockerfile`, `ingestao/requirements.txt` | Imagem do Cloud Run Job `clima-diario` (`python:3.12-slim` + `google-cloud-bigquery`) |

### Job diário de clima (`clima-diario`)

`ingestao/atualizar_clima.py` mantém em `pdm-ceasa.bronze.clima_historico`,
para as 5 cidades (Goiânia-GO, Cariacica-ES, Contagem-MG, Campo Grande-MS,
São José-SC), o dado **observado** até o último dia disponível no ERA5 e a
**previsão** dali até o teto do modelo. A cada execução:

1. Pede a Archive API (`models=era5`, `timezone=America/Sao_Paulo`) do dia
   seguinte ao último observado até hoje; cada data com as 5 variáveis não
   nulas vira observado (`fonte = 'open-meteo-archive-api/era5'`) — inclusive
   as que eram previsão. Data ainda nula (delay do ERA5, medido em ~7 dias)
   continua como previsão e é tentada de novo no dia seguinte.
2. Pede a Forecast API com `best_match` (16 dias contando hoje); se falhar,
   `ecmwf_ifs025` (15 dias). `fonte = 'open-meteo-forecast-api/<modelo>'`.
3. Grava com um único `MERGE` por `(data, estado)`, que nunca troca observado
   por previsão. `data_coleta` = dia da execução. Idempotente.

Falha de rede/API em qualquer cidade (ou os dois modelos de previsão falhando)
gera log `ERROR` e código de saída 1 — a execução aparece como falha no Cloud
Run e no Cloud Logging; as cidades que deram certo são gravadas mesmo assim.

**Implantação na GCP** (região `us-central1`):

| Recurso | Configuração |
|---|---|
| Cloud Run Job `clima-diario` | Imagem construída de `ingestao/` (Cloud Build); 1 tarefa, 1 CPU, 512 MiB, timeout 600 s, `max-retries 1`; env `PROJETO=pdm-ceasa` |
| Cloud Scheduler `clima-diario-trigger` | `0 6 * * *` em `America/Sao_Paulo` (antes do `ciclo-ceasa` das 14:00); POST no endpoint `:run` do job |
| Conta de serviço `clima-diario@pdm-ceasa.iam.gserviceaccount.com` | `roles/bigquery.jobUser` no projeto, `roles/bigquery.dataEditor` só no dataset `bronze`, `roles/run.invoker` só no job |

Operação manual (a partir da raiz do repositório):

```bash
# rodar localmente (Application Default Credentials)
pip install -r ingestao/requirements.txt
python ingestao/atualizar_clima.py --simular   # tudo menos gravar (MERGE em dry_run)
python ingestao/atualizar_clima.py             # grava na bronze

# reimplantar depois de alterar o script
gcloud run jobs deploy clima-diario --source ingestao/ --region us-central1 \
  --service-account clima-diario@pdm-ceasa.iam.gserviceaccount.com \
  --task-timeout 600 --max-retries 1 --memory 512Mi --set-env-vars PROJETO=pdm-ceasa

# executar agora no Cloud Run / ver o log
gcloud run jobs execute clima-diario --region us-central1 --wait
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="clima-diario"' --freshness=1d

# mudar horário ou pausar o agendamento
gcloud scheduler jobs update http clima-diario-trigger --location us-central1 --schedule "0 6 * * *"
gcloud scheduler jobs pause clima-diario-trigger --location us-central1
```

Conferência depois de uma execução: `sql/consultas/bronze/05_clima_historico_check.sql`.

**Fonte dos dados de clima:** [Open-Meteo](https://open-meteo.com) — Archive
API (reanálise ERA5, Copernicus/ECMWF) e Forecast API —, sob licença
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), uso gratuito não
comercial, sem chave de API.

### Cadeia diária prata/ouro (`atualizar-prata-ouro-diario`)

`pipelines/atualizar_prata_ouro.sh` recria, em ordem de dependência, as 8
tabelas do pipeline de 5 estados + clima e roda, depois de cada uma, a
consulta de conferência correspondente:

| Ordem | Construção | Conferência |
|---|---|---|
| 1 | `silver/09_clima_historico_bronze_to_silver.sql` | `consultas/silver/18_clima_historico_check.sql` |
| 2–6 | `silver/10_` a `14_` (GO, SC, MS, MG, ES) | `consultas/silver/19_` a `23_` |
| 7 | `silver/15_ceasa_unificado.sql` | `consultas/silver/24_ceasa_unificado_check.sql` |
| 8 | `gold/06_ceasa_unificado_semanal_quinzenal.sql` | `consultas/gold/16_ceasa_unificado_semanal_quinzenal_check.sql` |

Qualquer etapa (construção ou conferência) com erro interrompe a cadeia com
log `ERROR` e código 1 — nenhuma tabela seguinte é recriada sobre dado
incompleto. Cada script é `CREATE OR REPLACE TABLE` (rebuild total,
idempotente). Duração medida: ~2–3,5 min.

**Implantação na GCP** (região `us-central1`):

| Recurso | Configuração |
|---|---|
| Cloud Run Job `atualizar-prata-ouro-diario` | Imagem de `pipelines/Dockerfile` (base `google-cloud-cli:589.0.0-slim`, com `sql/` copiado); 1 CPU, 512 MiB, timeout 1.800 s, `max-retries 1` |
| Cloud Scheduler `atualizar-prata-ouro-diario-trigger` | `30 16 * * *` em `America/Sao_Paulo`, todo dia — depois do `clima-diario` (06:00) e do `ciclo-ceasa` (14:00, dias úteis, ~20 min) |
| Conta de serviço `atualizar-prata-ouro-diario@pdm-ceasa.iam.gserviceaccount.com` | `roles/bigquery.jobUser` no projeto; `dataViewer` em `bronze`; `dataEditor` em `silver` e `gold`; `run.invoker` só no job |

Os papéis nos datasets foram concedidos via `GRANT ... ON SCHEMA` (o
`bq add-iam-policy-binding` em dataset exige allowlisting). A conta não tem
`bigquery.datasets.create`: nenhum script da cadeia pode ter
`CREATE SCHEMA`.

Operação manual (a partir da raiz do repositório):

```bash
pipelines/atualizar_prata_ouro.sh --simular   # construção em dry_run, conferências de verdade
pipelines/atualizar_prata_ouro.sh             # recria as 8 tabelas

# reimplantar depois de alterar o script ou qualquer .sql da cadeia
gcloud builds submit . --config pipelines/cloudbuild.yaml --region us-central1
gcloud run jobs update atualizar-prata-ouro-diario --region us-central1 \
  --image us-central1-docker.pkg.dev/pdm-ceasa/cloud-run-source-deploy/atualizar-prata-ouro-diario:latest

# executar agora pelo agendador / ver o log
gcloud scheduler jobs run atualizar-prata-ouro-diario-trigger --location us-central1
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="atualizar-prata-ouro-diario"' --freshness=1d
```

O upload do build (contexto na raiz) é limitado a `pipelines/` e `sql/` pelo
`.gcloudignore` da raiz.

## Como executar

**O passo a passo completo está em [`docs/ingestao/ingestao.md`](docs/ingestao/ingestao.md)**,
com cada etapa pelo console do GCP e pelo Cloud Shell: preparar o projeto
(APIs, bucket, datasets), construir a imagem, criar o Cloud Run Job, fazer a
carga inicial, conferir, agendar no Cloud Scheduler e rodar sem o Cloud Run.

Resumo:

| Etapa | Como roda | Frequência |
|---|---|---|
| Ingestão das cinco CEASAs + Bronze, Silver e Gold | Cloud Run Job `ciclo-ceasa` (`entrypoint.sh`), disparado pelo Cloud Scheduler | todo dia útil |
| CSV histórico da GO (2010 em diante) | `ingestao/upload_historico.sh`, à mão | uma vez |
| Treino dos modelos e métricas | `sql/modelo/` e `sql/construir_tabelas/metricas/`, à mão | só com intenção de retreinar |

Todo `.sql` roda via CLI a partir da raiz do repositório:

```bash
bq query --project_id=pdm-ceasa --use_legacy_sql=false < caminho/do/arquivo.sql
```

Os da Bronze (`sql/construir_tabelas/bronze/`) recebem também o bucket:
`--parameter='bucket:STRING:gs://pdm-ceasa-dados'`.

Ordem de execução do pipeline (os passos 2 a 4 são o que o `entrypoint.sh`
faz a cada execução, depois da coleta):

1. `ingestao/upload_historico.sh` — sobe o CSV histórico para o bucket (uma vez)
2. `sql/construir_tabelas/bronze/01_*.sql` a `07_*.sql`, em ordem numérica
3. `sql/construir_tabelas/silver/01_*.sql` a `08_*.sql`, em ordem numérica
4. `sql/construir_tabelas/gold/01_*.sql` a `05_*.sql`, em ordem numérica
5. `sql/modelo/bronze/01_*.sql` a `05_*.sql`, em ordem
6. `sql/modelo/silver/01_*.sql` a `03_*.sql`, em ordem
7. `sql/modelo/gold/01_*.sql` a `06_*.sql`, em ordem
8. `sql/construir_tabelas/metricas/01_*.sql`, depois `02_*.sql`
9. `scripts/metricas_demo.py`, depois `scripts/metricas_demo_gold.py`

Os arquivos de `sql/consultas/` (conferência, avaliação, inferência) podem
rodar a qualquer momento depois que a tabela ou modelo correspondente existir.

**Não reexecutar por rotina** — tudo em `sql/modelo/`: cada arquivo contém
`CREATE OR REPLACE MODEL` e **retreina** ao rodar. Reexecutar sem mudança de
desenho não reproduz a métrica exata (`LINEAR_REG` tem inicialização
estocástica) e já custou tempo/crédito desnecessário numa reorganização
anterior. Para validar sintaxe sem treinar:

```bash
bq query --dry_run --use_legacy_sql=false < sql/modelo/<camada>/<arquivo>.sql
```

Retreino só acontece com intenção explícita de mudar desenho, dado de entrada
ou hiperparâmetro.

## Regras de tratamento da Silver

| Regra | Efeito |
|---|---|
| **R1** — dedup total (17 colunas da Bronze) | 0 linhas removidas (412.661 → 412.661) |
| **R2** — dedup ignorando `arquivo`/`layout` | 1.173 linhas removidas (→ 411.488) |
| **R3** — descarte de `categoria` e `codigo` | Sem efeito em linhas; remove colunas com prefixo ambíguo ou já sem uso |
| **R4** — normalização de texto e tipo | Sem efeito em linhas; padroniza `grupo`/`produto`/`embalagem` e converte preço/peso para FLOAT64 |
| **R5** — seleção de produto por densidade (2 janelas) | 372 → 274 → 224 → 184 → 141 produtos |
| **R6** — coerência de `preco_kg` | 1.321 linhas removidas (16 por incoerência + 1.305 por base de cálculo inválida) |
| **R7** — outlier de `preco_kg` por (produto, classe, ano) via IQR | 2.117 linhas removidas (298.826 → 296.709) |
| **R8** — de-para de grafia de produto (8 pares) | 0 linhas removidas, 141 produtos mantidos |
| **R9** — corte de classe (mantém 1 e 2) + materialização final | 164 linhas removidas (296.709 → 296.545) |

## Modelos

12 modelos, três algoritmos (regressão linear elastic net, árvore boosted,
ARIMA_PLUS) em quatro combinações de camada/granularidade:

| Modelo | Camada | Tipo | Alvo | Granularidade |
|---|---|---|---|---|
| `baseline.modelo_regressao_linear` | Bronze | LINEAR_REG | `preco_comum` em D+7 | Diária |
| `baseline.modelo_regressao_arvore` | Bronze | BOOSTED_TREE_REGRESSOR | `preco_comum` em D+7 | Diária |
| `baseline.modelo_serie_arima` | Bronze | ARIMA_PLUS (horizon=4) | Série de `preco_comum` | Diária |
| `silver.modelo_regressao_linear` | Silver | LINEAR_REG elastic net | `preco_comum` em D+7 | Diária |
| `silver.modelo_regressao_arvore` | Silver | BOOSTED_TREE_REGRESSOR | `preco_comum` em D+7 | Diária |
| `silver.modelo_serie_arima` | Silver | ARIMA_PLUS (horizon=60) | Série de `preco_comum` | Diária |
| `gold.modelo_regressao_linear_semanal` | Gold | LINEAR_REG elastic net | Média de `preco_comum` da semana seguinte | Semanal |
| `gold.modelo_regressao_arvore_semanal` | Gold | BOOSTED_TREE_REGRESSOR | Idem | Semanal |
| `gold.modelo_serie_arima_semanal` | Gold | ARIMA_PLUS (horizon=90) | Série de média semanal | Semanal |
| `gold.modelo_regressao_linear_mensal` | Gold | LINEAR_REG elastic net | Média de `preco_comum` do mês seguinte | Mensal |
| `gold.modelo_regressao_arvore_mensal` | Gold | BOOSTED_TREE_REGRESSOR | Idem | Mensal |
| `gold.modelo_serie_arima_mensal` | Gold | ARIMA_PLUS (horizon=24) | Série de média mensal | Mensal |

Os modelos de regressão nunca recebem preço da própria linha ou de linhas
futuras como feature — a Silver e a Gold acrescentam lags de preço passado
(5 lags diários na Silver; 5 lags semanais e 3 mensais na Gold), sempre
ancorados na data/período da própria observação.

## Resultados

Conteúdo vigente de `pdm-ceasa.metricas.comparacao_modelos` (12 linhas),
obtido via `SELECT * FROM pdm-ceasa.metricas.comparacao_modelos ORDER BY
camada, granularidade, modelo` em 2026-09-10. Os valores mudam a cada
retreino — esta é uma fotografia, não uma constante do repositório.

**Bloco formal** — `ML.EVALUATE` na partição de teste nunca vista no treino
(`data >= 2026-01-01` para Bronze/Silver; período equivalente de 2026 para a
Gold). ARIMA não tem partição de teste, por isso as três células ficam vazias:

| Camada | Granularidade | Modelo | R² | MAE | MSE | RMSE |
|---|---|---|---|---|---|---|
| Bronze | diária | regressao_linear | -1.535.674,71 (instável entre execuções) | 7.828,49 | 6,216 × 10⁹ | 78.843,86 |
| Bronze | diária | regressao_arvore | 0,3253 | 38,29 | 2.731,13 | 52,26 |
| Bronze | diária | serie_arima | — | — | — | — |
| Silver | diária | regressao_linear | 0,9513 | 8,64 | 192,53 | 13,88 |
| Silver | diária | regressao_arvore | 0,9605 | 6,83 | 156,03 | 12,49 |
| Silver | diária | serie_arima | — | — | — | — |
| Gold | semanal | regressao_linear | 0,9622 | 7,46 | 147,60 | 12,15 |
| Gold | semanal | regressao_arvore | 0,9700 | 5,95 | 117,33 | 10,83 |
| Gold | semanal | serie_arima | — | — | — | — |
| Gold | mensal | regressao_linear | 0,9236 | 11,42 | 298,25 | 17,27 |
| Gold | mensal | regressao_arvore | 0,9347 | 9,59 | 254,67 | 15,96 |
| Gold | mensal | serie_arima | — | — | — | — |

**Bloco demo** — erro calculado por fora, comparando `ML.PREDICT`/`ML.FORECAST`
com o `preco_comum` observado no recorte de demo (2026-09-01, 03 e 04, nunca
vistas em nenhum treino). É o único bloco com número para os três ARIMA,
porque não depende de partição de teste:

| Camada | Granularidade | Modelo | MAE demo | RMSE demo | n obs |
|---|---|---|---|---|---|
| Bronze | diária | regressao_linear | 103.898,65 | 287.567,26 | 659 |
| Bronze | diária | regressao_arvore | 38,85 | 53,69 | 659 |
| Bronze | diária | serie_arima | 4,84 | 9,70 | 266 |
| Silver | diária | regressao_linear | 8,94 | 16,73 | 426 |
| Silver | diária | regressao_arvore | 7,01 | 15,42 | 426 |
| Silver | diária | serie_arima | 7,71 | 16,34 | 225 |
| Gold | semanal | regressao_linear | 8,90 | 16,88 | 426 |
| Gold | semanal | regressao_arvore | 6,93 | 15,50 | 426 |
| Gold | semanal | serie_arima | 7,14 | 14,92 | 426 |
| Gold | mensal | regressao_linear | 12,73 | 19,46 | 426 |
| Gold | mensal | regressao_arvore | 10,37 | 18,97 | 426 |
| Gold | mensal | serie_arima | 9,35 | 18,23 | 426 |

**Ressalvas obrigatórias:**

- A diferença entre Bronze e Silver **não isola o efeito da limpeza**: a
  Silver tem limpeza de dado *e* engenharia de features (os 5 lags de preço
  passado) que a Bronze não tem. A diferença mede os dois efeitos somados —
  por isso o salto de R² de 0,3253 (melhor caso Bronze) para 0,96+ (Silver)
  não pode ser atribuído só à limpeza.
- O alvo da Gold é **média de preço do período** (semana ou mês seguinte),
  não o preço de um dia como em Bronze/Silver. O erro absoluto menor da Gold
  (MAE de 5,95 a 11,42, contra 6,83 a 8,64 na Silver) é esperado por
  construção da métrica — a média suaviza variação — e não é comparável em
  escala com as camadas diárias.

Achado adicional registrado na `observacao` da tabela, não corrigido: no
`gold.modelo_serie_arima_semanal`, a série `banana_maca` classe 2 teve
`AUTO_FREQUENCY` inferindo passo de ~105 dias (183 das 184 séries avaliadas
inferiram o passo semanal esperado de 7 dias), estendendo sua previsão até
2049-09-27 — mesmo padrão de extrapolação anômala já visto na Silver.

## Limitações conhecidas

- **`preco_minimo`/`preco_maximo` incoerentes**: cerca de 11.700 linhas têm
  `preco_comum` fora do intervalo `[preco_minimo, preco_maximo]` da própria
  linha; 96% concentradas antes de 2017. Não corrigido em nenhuma camada.
- **348 semanas com cotação em 7 dias**, incluindo domingo — a CEASA
  tipicamente não opera aos domingos; achado não investigado a fundo.
- **Séries ARIMA com extrapolação anômala**: quando `AUTO_FREQUENCY` infere
  passo irregular (produto com poucas cotações espaçadas), o horizonte pode
  projetar dezenas de anos à frente (ex.: uma série chegou a prever até
  2072). Comportamento nativo do `ARIMA_PLUS`, não filtrado.
- **5 produtos com classe 1 mais cara que classe 2 invertida** — ou seja,
  classe 1 (nominalmente superior) aparece mais barata que classe 2 em pelo
  menos 5 produtos. Não corrigido; classe é tratada como vier da fonte.
- **89 séries (17,5% dos 508 pares produto/classe da Bronze) não têm modelo
  ARIMA algum**, por histórico insuficiente (1-2 pontos); mais algumas falham
  por frequência irregular demais para o `ARIMA_PLUS` estabelecer um passo.
- **26 dos 210 pares produto/classe da Gold estão descontinuados** (última
  cotação real antes de 2025) e não alcançam as datas recentes com nenhum
  horizonte razoável de `ML.FORECAST`.

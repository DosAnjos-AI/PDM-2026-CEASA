# 🛫 Orquestração com Airflow

Orquestrador do projeto CEASA: dispara os jobs batch e o gerador de eventos, e faz o health check dos serviços no Cloud Run.

> ✅ **Status: ativo desde 2026-12-01.** O Airflow roda na VM `airflow-ceasa` e assumiu os 4 gatilhos do Cloud Scheduler, que estão **pausados, não apagados**. `gerador_eventos` e `streaming_ponta_a_ponta` são manuais (sem agenda). Para voltar ao Scheduler: `bash orquestracao/airflow/infra/alternar_scheduler.sh retomar` e pausar as DAGs.

## 📁 Estrutura

```
orquestracao/airflow/
  docker-compose.yaml        Airflow 2.10 (LocalExecutor + Postgres), notebook ou VM
  .env.exemplo               configuração; copiar para .env (não versionado)
  dags/
    comum.py                 configuração, leitura de SQL do repositório, alerta de falha
    ceasa_ingestao_diaria.py coleta (dia útil) -> defasagem -> prata/ouro -> conferência
    clima_diario.py          job clima-diario, todo dia
    mlops_treino_semanal.py  treino-precos -> conferência em mlops.execucoes
    saude_servicos.py        health check a cada 15 min (só leitura)
    gerador_eventos.py       publica cotações como eventos no Pub/Sub (manual)
    streaming_ponta_a_ponta.py  checa API e Dataflow, publica, espera e confere o tempo real (manual)
  infra/criar_vm.sh          cria a VM e2-medium e dá os papéis (não executado)
  infra/alternar_scheduler.sh pausa/retoma os gatilhos do Scheduler substituídos (não executado)
```

As consultas **não** ficam nas DAGs. Elas leem os `.sql` de `sql/`, que é montado somente leitura no contêiner:

| Consulta | Usada por |
|---|---|
| `sql/consultas/silver/25_defasagem_cadeia_check.sql` (já existia) | `ceasa_ingestao_diaria` |
| `sql/consultas/silver/26_frescor_unificado_check.sql` | `ceasa_ingestao_diaria`, `saude_servicos` |
| `sql/consultas/silver/27_amostra_eventos_gerador.sql` | `gerador_eventos`, `streaming_ponta_a_ponta` |
| `sql/consultas/silver/29_lote_streaming_check.sql` | `streaming_ponta_a_ponta` |
| `sql/consultas/metricas/05_execucoes_mlops_check.sql` | `mlops_treino_semanal`, `saude_servicos` |

## 🗺️ DAGs

| DAG | Agenda (horário de Brasília) | O que faz | Substitui |
|---|---|---|---|
| `clima_diario` | 06:00, todo dia | roda `clima-diario` | gatilho `clima-diario-trigger` |
| `ceasa_ingestao_diaria` | 14:00, todo dia | em dia útil roda `ciclo-ceasa`; todo dia registra a defasagem da cadeia, roda `atualizar-prata-ouro-diario` e confere frescor, nulos e faixa de preço da silver | gatilhos `ciclo-ceasa-scheduler-trigger` e `atualizar-prata-ouro-diario-trigger` |
| `mlops_treino_semanal` | terça, 17:00 | roda `treino-precos` (treino e campeão) e confere o registro em `mlops.execucoes` | gatilho `treino-precos-semanal` |
| `saude_servicos` | a cada 15 min | HTTP do `app-precos` e da `api-inferencia` (com token), última execução de cada Cloud Run Job, frescor da silver, prazos e falhas do MLOps | nada (complementa o Cloud Monitoring) |
| `gerador_eventos` | manual | publica cotações reais dos últimos 7 dias com a data de hoje no tópico `cotacoes-eventos`, com fração de anomalias injetadas (parâmetros) | nada (novo) |
| `streaming_ponta_a_ponta` | manual | checa a API (`/health` com token) e o job do Dataflow, publica N eventos, espera todos chegarem ao BigQuery e confere faltantes, rejeitados e detecção das anomalias. Execução real em 01/12: 50/50 em 44 s | nada (novo); é a demonstração do tempo real |

O caminho por evento (log sink → Pub/Sub → Eventarc → Workflows) **continua como está**. O Airflow fica com o agendamento, a conferência e a observabilidade.

## 🚀 Rodar no notebook

```bash
gcloud auth application-default login          # credencial usada pelas DAGs
cd orquestracao/airflow
cp .env.exemplo .env                            # descomentar GCLOUD_CONFIG_DIR
docker compose up airflow-init
docker compose up -d
```

O painel fica em http://localhost:8080. As DAGs aparecem pausadas. Para testar sem agendar, use **Trigger DAG** na `saude_servicos`, que é só leitura.

## ☁️ Rodar na VM

`bash orquestracao/airflow/infra/criar_vm.sh` cria a VM `airflow-ceasa` (e2-medium, cerca de US$ 25/mês ligada 24h) com a conta própria `airflow-orquestrador`, criada pelo script. O acesso ao painel é **só por túnel IAP**, porque a porta 8080 não é exposta. Os passos estão no cabeçalho do script.

## ✅ Checklist de ativação (nesta ordem)

1. Subir no notebook e disparar a `saude_servicos` à mão: todas as tarefas verdes, exceto `http_api_inferencia`, que fica pulada enquanto a API não existir.
2. Disparar à mão a `ceasa_ingestao_diaria` e a `mlops_treino_semanal` uma vez cada, conferindo os logs.
3. Criar a VM e subir o Airflow nela.
4. **Pausar no Cloud Scheduler** os gatilhos da coluna "Substitui" com `bash orquestracao/airflow/infra/alternar_scheduler.sh pausar`. Sem isso, cada job roda duas vezes. Para voltar atrás, use `retomar` e pause as DAGs.
5. Despausar as DAGs agendadas no painel.
6. Tempo real: com o Dataflow ligado (`pipelines/streaming/executar.sh iniciar`), disparar `streaming_ponta_a_ponta`. Se o job estiver desligado, a DAG para em `checar_job` com a instrução.

## ⚠️ Pontos conhecidos

- **Trava contra disparo fora de hora (`comum.no_horario`).** Ao despausar uma DAG, ou quando a VM volta depois de ficar parada, o Airflow cria na hora a execução do último horário perdido. As DAGs que disparam jobs começam por uma trava que pula a execução agendada com mais de 1 h de atraso. Assim, despausar o treino numa quarta não retreina o modelo pela terça. Execução manual sempre passa.
- **O job do Dataflow é consultado pela API REST**, e não pelo `DataflowHook`, que exige o provider do Apache Beam (ausente na imagem oficial).

- No fim de semana a DAG de ingestão pula só a coleta, porque não há pregão. Prata/ouro roda igual, porque é ela que leva o clima do fim de semana para a silver, como o plano B das 16:30 faz hoje. A hora muda de 16:30 para 14:00.
- O gatilho `ciclo-ceasa-scheduler-trigger` usa o fuso `America/Cayenne` (UTC−3, mesmo horário de Brasília). A DAG usa `America/Sao_Paulo`.
- A `saude_servicos` assume que o `app-precos` responde sem autenticação em `/_stcore/health`. Se o serviço passar a exigir IAM, a checagem precisa enviar um token de identidade.

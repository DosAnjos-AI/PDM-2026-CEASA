# 🛫 Orquestração com Airflow

Orquestrador do projeto CEASA: dispara os jobs batch e o gerador de eventos, e faz o health check dos serviços no Cloud Run.

> ⚠️ **Status: código pronto, nada ativo.** Todas as DAGs nascem **pausadas**. A VM não foi criada. Os gatilhos do Cloud Scheduler continuam sendo os responsáveis pelos jobs até alguém decidir trocar.

## 📁 Estrutura

```
orquestracao/airflow/
  docker-compose.yaml        Airflow 2.10 (LocalExecutor + Postgres), notebook ou VM
  .env.exemplo               configuração; copiar para .env (não versionado)
  dags/
    comum.py                 configuração, leitura de SQL do repositório, alerta de falha
    ceasa_ingestao_diaria.py coleta + clima -> defasagem -> prata/ouro -> conferência
    mlops_treino_semanal.py  treino-precos -> conferência em mlops.execucoes
    saude_servicos.py        health check a cada 15 min (só leitura)
    gerador_eventos.py       publica cotações como eventos no Pub/Sub (manual)
  infra/criar_vm.sh          cria a VM e2-medium e dá os papéis (não executado)
```

As consultas **não** ficam nas DAGs. Elas leem os `.sql` de `sql/`, que é montado somente leitura no contêiner:

| Consulta | Usada por |
|---|---|
| `sql/consultas/silver/25_defasagem_cadeia_check.sql` (já existia) | `ceasa_ingestao_diaria` |
| `sql/consultas/silver/26_frescor_unificado_check.sql` | `ceasa_ingestao_diaria`, `saude_servicos` |
| `sql/consultas/silver/27_amostra_eventos_gerador.sql` | `gerador_eventos` |
| `sql/consultas/metricas/05_execucoes_mlops_check.sql` | `mlops_treino_semanal`, `saude_servicos` |

## 🗺️ DAGs

| DAG | Agenda (horário de Brasília) | O que faz | Substitui |
|---|---|---|---|
| `ceasa_ingestao_diaria` | 14:00, segunda a sexta | `ciclo-ceasa` e `clima-diario` em paralelo, registra a defasagem da cadeia, roda `atualizar-prata-ouro-diario` e confere frescor, nulos e faixa de preço da silver | gatilhos `ciclo-ceasa-scheduler-trigger`, `clima-diario-trigger` e `atualizar-prata-ouro-diario-trigger` |
| `mlops_treino_semanal` | terça, 17:00 | roda `treino-precos` (treino e campeão) e confere o registro em `mlops.execucoes` | gatilho `treino-precos-semanal` |
| `saude_servicos` | a cada 15 min | HTTP do `app-precos` e da API de inferência, última execução de cada Cloud Run Job, frescor da silver, prazos e falhas do MLOps | nada (complementa o Cloud Monitoring) |
| `gerador_eventos` | manual | sorteia cotações recentes da silver e publica no tópico `cotacoes-eventos` | nada (novo) |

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

## ☁️ Rodar na VM (quando aprovado)

`bash orquestracao/airflow/infra/criar_vm.sh` cria a VM `airflow-ceasa` (e2-medium, cerca de US$ 25/mês ligada 24h) com a conta `airflow-mlops`. O acesso ao painel é **só por túnel IAP**, porque a porta 8080 não é exposta. Os passos estão no cabeçalho do script.

## ✅ Checklist de ativação (nesta ordem)

1. Subir no notebook e disparar a `saude_servicos` à mão: todas as tarefas verdes, exceto `http_api_inferencia`, que fica pulada enquanto a API não existir.
2. Disparar à mão a `ceasa_ingestao_diaria` e a `mlops_treino_semanal` uma vez cada, conferindo os logs.
3. Criar a VM e subir o Airflow nela.
4. **Pausar no Cloud Scheduler** os gatilhos da coluna "Substitui". Sem isso, cada job roda duas vezes.
5. Despausar as DAGs agendadas no painel.
6. `gerador_eventos`: só depois de criado o tópico `cotacoes-eventos` e combinado o payload com quem faz o Dataflow. O formato está na docstring da DAG.

## ⚠️ Pontos conhecidos

- `clima-diario` hoje roda **todo dia**, e a DAG de ingestão roda só em dia útil. Se o clima do fim de semana importar, manter o gatilho de fim de semana ou criar uma DAG própria.
- O gatilho `ciclo-ceasa-scheduler-trigger` usa o fuso `America/Cayenne` (UTC−3, mesmo horário de Brasília). A DAG usa `America/Sao_Paulo`.
- A `saude_servicos` assume que o `app-precos` responde sem autenticação em `/_stcore/health`. Se o serviço passar a exigir IAM, a checagem precisa enviar um token de identidade.

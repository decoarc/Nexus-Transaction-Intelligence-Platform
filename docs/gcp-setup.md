# Setup do GCP para a camada analítica (BigQuery)

O núcleo do Nexus, o `docker compose up`, o `poe check` e a CI **não precisam de GCP**. Mas, com o GCP configurado, o `poe check` passa a usá-lo e a cobrar (veja o passo 6). Este guia só vale para quem vai rodar o `nexus sync` contra o BigQuery real. Quem cria o projeto e liga o faturamento é você, porque isso exige a sua conta de cobrança.

> **Aviso: use um projeto só do Nexus.** O `gcloud` costuma ter um projeto ativo que é de outro trabalho. O Nexus **nunca** usa o projeto padrão do `gcloud`: o projeto vem só de `NEXUS_BQ_PROJECT`, e sem essa variável o pipeline se recusa a rodar. Mesmo assim, antes de qualquer comando, crie e ative uma configuração separada do `gcloud` para o Nexus (passo 1) e confira com `gcloud config configurations list` qual está ativa. Os comandos abaixo usam `<PROJECT_ID>` e `<BILLING_ACCOUNT_ID>`; troque pelos seus valores.

## 1. Configuração separada do `gcloud`

```bash
gcloud config configurations create nexus     # cria e ativa
gcloud auth login                             # entra com a sua conta
gcloud config configurations list             # confira: IS_ACTIVE=True na linha "nexus"
```

## 2. Criar o projeto

O id do projeto é global e não pode ser reaproveitado. Escolha um que seja só do Nexus.

```bash
gcloud projects create <PROJECT_ID> --name=nexus
gcloud config set project <PROJECT_ID>        # vale só na configuração "nexus"
```

Também dá para criar pelo console (https://console.cloud.google.com/projectcreate).

## 3. Ligar o faturamento e ativar a API

```bash
gcloud billing accounts list                  # descubra o <BILLING_ACCOUNT_ID>
gcloud billing projects link <PROJECT_ID> --billing-account=<BILLING_ACCOUNT_ID>
gcloud services enable bigquery.googleapis.com --project=<PROJECT_ID>
```

## 4. Alerta de orçamento (US$ 5)

O uso foi pensado para o nível gratuito (1 TiB de consulta e 10 GB de armazenamento por mês; load jobs a partir de arquivo local não são cobrados). O alerta avisa aos 50%, 90% e 100% de US$ 5. Ele **avisa, não bloqueia**: o teto de cada consulta é o `NEXUS_BQ_MAX_BYTES_BILLED`.

```bash
gcloud billing budgets create \
  --billing-account=<BILLING_ACCOUNT_ID> \
  --display-name=nexus \
  --budget-amount=5USD \
  --threshold-rule=percent=0.5 \
  --threshold-rule=percent=0.9 \
  --threshold-rule=percent=1.0
```

Sem filtro, o orçamento vale para a conta de cobrança inteira. Para limitá-lo ao Nexus, acrescente `--filter-projects=projects/<PROJECT_ID>`. Se o `gcloud` pedir, ative `billingbudgets.googleapis.com`.

Num projeto recém-criado, o comando pode falhar com `USER_PROJECT_DENIED` mesmo com a API ativa. Nesse caso, crie o alerta no console, em Faturamento > Orçamentos e limites:
- **Tipo:** somente alertas.
- **Projetos:** só o do Nexus.
- **Economia:** desmarque os créditos, para o alerta acompanhar o custo bruto.

O valor é na moeda da conta de cobrança (uma conta em reais pede o valor em R$).

## 5. Credenciais da aplicação

O pipeline usa Application Default Credentials.

```bash
gcloud auth application-default login
```

- **Consentimento:** na tela do Google, marque todas as permissões. Sem a do Google Cloud (`cloud-platform`), o comando falha com "scope is required but not consented".
- **Alcance:** as credenciais ficam num arquivo único do usuário (`%APPDATA%\gcloud\application_default_credentials.json` no Windows, `~/.config/gcloud/` no Linux e macOS), e valem para **todo** programa local que use ADC, não só para a configuração `nexus` do `gcloud`. Quem usa ADC com outra conta precisa refazer o login ao alternar. O Nexus não depende do projeto das credenciais: o projeto vem sempre de `NEXUS_BQ_PROJECT`.

## 6. Variáveis do Nexus

No `.env` (veja `.env.example`):

```
NEXUS_BQ_PROJECT=<PROJECT_ID>
NEXUS_BQ_DATASET=nexus
NEXUS_BQ_LOCATION=US
```

`NEXUS_BQ_PROJECT` é obrigatória. `NEXUS_BQ_MAX_BYTES_BILLED` é opcional (padrão de 10 GB por consulta).

> **Atenção: com `NEXUS_BQ_PROJECT` no `.env`, o `poe check` cobra.** A tarefa `test` do `poe check` roda `pytest` sem filtro, e os testes marcados `bigquery` só se pulam quando falta `NEXUS_BQ_PROJECT`. Com a variável definida, cada `poe check` roda contra o BigQuery real a suíte do sync (Fase 5) e a de equivalência do grafo (Fase 6), que carrega o `tiny` e roda cerca de 21 testes GQL (4 a 5 min). Cabe na camada gratuita, mas é cobrado. Para evitar, rode `uv run pytest -m "not bigquery"` no lugar da tarefa `test`, ou tire a variável do `.env` enquanto não usa o BigQuery.

## 7. Criar o dataset e as tabelas

Pare as escritas (API e workers) e faça a carga inicial sem margem:

```bash
uv run nexus sync init                      # idempotente: pode rodar de novo sem efeito
uv run nexus sync run --lag 0 --quiet-db    # carga inicial (sem teto de linhas), banco parado
uv run nexus sync status
uv run nexus sync verify
```

Com a margem padrão, a marca das tabelas só de inserção só avança quando um instantâneo amadurece (5 min depois): a carga inicial copiaria tudo, deixaria a marca em 0, e a rodada seguinte copiaria tudo de novo. Depois da carga inicial, as rodadas incrementais (`nexus sync run` ou `nexus jobs enqueue sync`) rodam com o banco em uso.

### Depois de `nexus seed --reset`

O reset apaga o `sync_state` e recomeça os ids em 1, então o destino guarda o conteúdo do dataset anterior sob os mesmos ids. O `sync run` recusa essas tabelas (destino com linhas e sem marca no MySQL) e sai com erro. Pare as escritas e recrie o destino:

```bash
uv run nexus sync init --recreate           # apaga e recria as tabelas de destino e zera a marca
uv run nexus sync run --lag 0 --quiet-db
uv run nexus sync verify
```

`--table` limita o `--recreate` a algumas tabelas.

## 8. Grafo e benchmark 5

O Property Graph `nexus_graph` e as duas visões de que ele depende (`graph_transfer_pairs` e `graph_shared_identifiers`) ficam no mesmo dataset, sobre as tabelas do sync ([ADR-010](adr/010-grafo-sobre-visoes.md)):

```bash
uv run nexus graph init                     # idempotente; rode de novo depois de `sync init --recreate`
uv run nexus graph query q2 --engine both --seed 2960 --depth 5   # uma pergunta nas duas bases
```

Para o benchmark 5 (CTE recursiva × GQL), o banco precisa do perfil `medium` com alertas, tudo sincronizado. Deixe a API e os workers parados:

```bash
uv run nexus seed --profile medium          # se o perfil ainda não estiver carregado
uv run nexus detect                         # alertas no período inteiro (Q3 e Q4 partem deles)
uv run nexus sync run --lag 0 --quiet-db
uv run nexus sync verify
uv run nexus graph init
uv run nexus bench graph --profile medium --admin-url mysql+pymysql://root:root@127.0.0.1:3306/nexus
```

O benchmark confere o sync e a contagem do perfil antes de medir e se recusa a rodar se algo não bater. Toda consulta GQL é estimada por dry run antes de rodar, e a matriz para quando a soma passaria de 50 GiB cobrados. O `--admin-url` ajusta o buffer pool para 4 GiB, como nos outros benchmarks. Sem ele, o MySQL fica no padrão de 128 MB, lê do disco e passa do teto de 120 s em Q3. No `medium`, a rodada leva de 1 a 2 h e cobra cerca de 17 GiB. A partir de 26/04/2027, o processamento de grafo do BigQuery pode exigir a edição Enterprise, e reproduzir o benchmark pode deixar de caber no modo sob demanda.

## Apagar tudo

Só o dataset (mantém o projeto):

```bash
bq rm -r -d <PROJECT_ID>:nexus
```

Ou desligar o projeto inteiro (ele fica pendente de exclusão por 30 dias, e o faturamento para):

```bash
gcloud projects delete <PROJECT_ID>
```

Depois de apagar o dataset, a marca d'água no MySQL continua apontando para o que já foi sincronizado. Para recomeçar do zero sem apagar o dataset, use `nexus sync init --recreate`, que recria as tabelas de destino e zera a marca delas no `sync_state`.

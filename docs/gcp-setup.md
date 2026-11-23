# Setup do GCP para a camada analítica (BigQuery)

O núcleo do Nexus, o `docker compose up`, o `poe check` e a CI **não precisam de GCP**. Este guia só vale para quem vai rodar o `nexus sync` contra o BigQuery real. Quem cria o projeto e liga o faturamento é você, porque isso exige a sua conta de cobrança.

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

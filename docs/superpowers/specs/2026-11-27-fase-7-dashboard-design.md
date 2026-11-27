# Fase 7 — Dashboard mínimo e GIF de demonstração (design)

**Data:** 2026-11-27 · **Spec:** [`spec.md`](../../../spec.md) §6 Módulo F (dashboard mínimo), §11 (fase 7), §12 (README com demonstração) · **Base:** `main` com as Fases 1–6 (merge do PR #8)

## Intenção

Este é um portfólio para vaga de MySQL + Python. A Fase 7 existe para que **quem vê o GIF ou abre o dashboard entenda em poucos segundos o que é o projeto**: dados gerados com gabarito (*ground truth*), regras de detecção medidas contra esse gabarito e o grafo que mostra a fraude em rede. É a única fase que mostra o projeto rodando; as outras camadas (ledger, sync para o BigQuery, benchmarks, SQL × GQL) continuam contadas pelo README.

O usuário escolheu o "fluxo de detecção com contexto nas bordas": além das três telas da spec (lista, detalhe, grafo), o dashboard mostra os números do dataset e a precisão e o recall de cada regra. Esses números diferenciam o projeto de um CRUD com gráfico, e as precisões baixas das regras de compartilhamento (32% e 38% no `small`) aparecem de propósito: mostrar onde a regra erra faz parte da conclusão honesta (spec §12).

## Estado atual (o que já existe)

- **API** (`src/nexus/api/app.py`): FastAPI síncrona (ADR-008), rotas `def`, engine em `app.state.engine`, `create_app(engine)` para testes. Rotas só de transferências e contas (`/transfers`, `/accounts/{id}`, `/accounts/{id}/entries`). Contas e transferências saem pelo `public_id` (UUID), nunca pelo `id` interno. Paginação por cursor opaco em base64 (`_encode`/`_decode` em `src/nexus/transfers/queries.py`, com `InvalidCursorError` → 400), resposta `Page[T]` (`items`, `next_cursor`), `limit` de 1 a 200.
- **Alertas:** `risk_alerts` (`rule_id`, `account_id`, `window_start`, `window_end`, `severity` low/medium/high, `status` open/investigating/dismissed/confirmed, chave única regra/conta/dia) e `alert_evidence` (`evidence_type` transfer/account/device/identifier/path, `ref_id`, `details` JSON). O que cada regra grava:
  - `circular_transfer`: uma evidência `path` com `{"accounts": [ids internos], "transfers": [ids internos]}`.
  - `high_frequency` e `destination_concentration`: evidências `transfer` (`ref_id` = transferência).
  - `shared_device` e `shared_identifier`: uma evidência `device` ou `identifier` (`ref_id` = dispositivo ou identificador) com `{"other_accounts": [...], "group_customers": n, "type": ...}`.
  - Toda regra: o resumo do hit vira uma evidência `account` (`persist.py`).
- **Regras** (`src/nexus/risk/catalog.py`): cinco, cada uma com código, versão e descrição em português. `nexus.risk.report.rule_metrics(conn, code)` devolve `Metrics(alerted, true_positives, relevant, precision, recall)` contra `ground_truth_cases`.
- **Vizinhança:** `src/nexus/graph/queries/q3_neighborhood.sql` (CTE recursiva sobre transferências `posted` sem a conta de sistema, `Owns`, `Uses` e `SharesIdentifier`) devolve nós e distância, **sem arestas**. É a consulta do benchmark 5 e tem teste de equivalência com o GQL.
- **Dados:** `poe seed` carrega o `small` (2.000 clientes, 2.375 contas, 12.856 transferências, 5 cenários plantados de cada tipo), mas **não roda a detecção**; `poe report` faz seed, `nexus detect` e o relatório.
- **Dados pessoais** (ADR-009): telefone, e-mail, endereço e impressão digital do dispositivo existem só como HMAC. Nada disso sai pela API.

## Objetivos

1. **Uma tela só** (escolha do usuário entre "uma tela" e "duas páginas"), servida pela própria API em `/`:
   - **Cabeçalho fixo:** contas de cliente, transferências e total de alertas.
   - **Faixa de regras:** as cinco regras, cada uma com descrição, precisão e recall. Clicar numa regra filtra a lista por ela (é o filtro de regra da spec).
   - **Esquerda:** lista de alertas com filtros de período, regra e status, paginada por cursor ("carregar mais"), cada linha com o selo do gabarito.
   - **Direita:** o alerta selecionado, com as evidências em texto legível e o grafo da vizinhança em Cytoscape.js, com os elementos das evidências destacados (o anel em vermelho, por exemplo) e o resto da vizinhança neutro.
   - Um link discreto no painel do grafo para `docs/results/bench-graph.md` ("esta vizinhança também foi escrita em GQL → benchmark 5").
2. **Rotas JSON novas**, testadas como as atuais.
3. **GIF de demonstração** gerado por script reproduzível, versionado em `docs/demo.gif` e exibido no topo do README.
4. **Comando de preparo da demo:** seed do `small` mais a detecção em um passo.
5. **README:** seção da Fase 7 (como rodar o dashboard), o GIF e a Fase 7 fora de "próximas fases".

## Não objetivos

- GQL ou BigQuery no dashboard. O grafo vem só do MySQL (decisão minha, aceita pelo usuário): o critério de sucesso é rodar em máquina limpa com `docker compose up`, cada consulta GQL é cobrada e o GIF tem de ser reproduzível sem GCP. A comparação SQL × GQL fica no relatório da Fase 6.
- Autenticação, edição de dados e mudança de status de alerta (spec §6 Módulo F).
- Métricas de sistema (spec §6 Módulo F).
- Front com build (Node, Vite, React) e framework JS.
- Mudar `q3_neighborhood.sql`: ela pertence ao benchmark 5 e à equivalência com o GQL.

## Anti-objetivos

- Expor qualquer hash ou valor de dado pessoal, mesmo que hasheado. Um identificador aparece só pelo tipo (telefone, e-mail, endereço); um dispositivo, por um rótulo neutro.
- Expor `id` interno de conta ou transferência onde a API já usa UUID.
- Um grafo ilegível: centenas de nós embolados no GIF contam o contrário do que se quer.
- Um dashboard que só funciona com uma configuração especial: tem de abrir com `poe api` depois do preparo.

## Restrições

- Python 3.12, FastAPI síncrona, SQLAlchemy Core com `text()`/consultas como no resto do código, mypy strict, ruff, `poe check` verde.
- Sem dependência nova de runtime. O Cytoscape.js entra como arquivo copiado (minificado, com a licença MIT ao lado), sem CDN, para a página funcionar offline.
- As dependências do GIF (Playwright e afins) não entram no grupo `dev` nem na CI: ficam num grupo próprio, instalado só por quem gera o GIF.
- O pacote é construído com `uv_build`: os arquivos estáticos ficam dentro de `src/nexus/` para serem servidos do pacote instalado (o builder confirma que o `uv_build` os inclui).

## Abordagens consideradas

| Abordagem | Como | Troca |
| --- | --- | --- |
| **A) Página estática + JS puro + Cytoscape.js, servida pela FastAPI** (escolhida) | Rotas JSON novas, um `index.html`, um `.js` e um `.css` em `src/nexus/api/static/`, Cytoscape copiado | O JS da tela é escrito à mão (estimativa: ~300 linhas), sem framework e sem teste automatizado de front |
| B) Jinja2 + htmx | O servidor devolve o HTML do painel a cada clique | Duas dependências novas; o grafo exige JS de qualquer forma, e o código se divide em dois estilos |
| C) Front separado (Vite + React em `web/`) | SPA consumindo a API | Toolchain Node, build e CI a mais, e o foco sai de MySQL + Python |

O usuário escolheu A: é o menor caminho que mantém o build 100% Python, e o trabalho que a vaga olha (a consulta do grafo com arestas, as rotas e a paginação) fica em SQL e Python.

## Decisões

### Rotas

Todas `GET`, só leitura, no mesmo `create_app`. Os nomes dos campos abaixo são a intenção; o builder ajusta os detalhes de modelo Pydantic.

- **`GET /`** devolve o `index.html`; **`/static/...`** serve JS, CSS e o Cytoscape (`StaticFiles`).
- **`GET /stats`**: `{customer_accounts, transfers, alerts}`. Contagens simples no MySQL.
- **`GET /rules`**: as versões ativas, cada uma com `code`, `version`, `description`, `params`, `alerts` (número de linhas em `risk_alerts` da regra: é o que a lista filtrada mostra), `unit` (`account` ou `customer`, de `report.TARGETS`), `precision`, `recall` (as duas `null` quando não há gabarito ou nenhum alertado). Na faixa, o número exibido é `alerts`, o mesmo da lista; precisão e recall levam a unidade em texto pequeno ("por conta" ou "por cliente"), para o 61 do relatório não aparecer ao lado de um número diferente de linhas (decisão minha). Usa `rule_metrics` do `report.py`. Sem cache (decisão minha): se no `small` a rota passar de ~1 s, o builder guarda o resultado no `app.state` no startup e diz isso no PR.
- **`GET /alerts`**: filtros `rule` (código), `status`, `window_from`, `window_to` (sobre `window_start`, `[from, to)`), `limit`, `cursor`. Ordem `window_start DESC, id DESC`, com cursor no mesmo esquema do `list_transfers` (tipo próprio no payload, por exemplo `"k": "a"`). Item: `id` (o `id` do alerta: alertas não têm `public_id`, e o número é útil para citar um alerta), `rule`, `account_id` (UUID), `window_start`, `severity`, `status`. Filtro inválido → 422 (`InvalidFilterError`), cursor inválido → 400.
- **`GET /alerts/{id}`**: o alerta e as evidências **resolvidas para exibição**: transferências com UUID, valor, horário e contas de origem e destino em UUID; o caminho do anel como lista ordenada de contas e transferências; dispositivo como rótulo (`device #<id interno>`, que não é dado pessoal) e as outras contas do grupo em UUID; identificador só com o tipo. Alerta inexistente → 404.
- **`GET /alerts/{id}/graph`**: o grafo para o Cytoscape: `nodes` (`id` estável no front, `type` Account/Customer/Device/Identifier, `label`, `highlight` booleano) e `edges` (`source`, `target`, `type` Transfers/Owns/Uses/HasIdentifier, `highlight`, e para Transfers a contagem e a soma em centavos do par), mais `truncated` booleano.

O grafo é por alerta, e não por conta (decisão minha): é o alerta que sabe o que destacar.

### Selo do gabarito

Escolha do usuário: cada alerta mostra, na lista e no detalhe, se bate com o gabarito do gerador. É o que permite ao GIF mostrar *onde* a regra erra, e não só o percentual da faixa. Campo `ground_truth` em `/alerts` e `/alerts/{id}`, com a mesma régua do `report.py`, na unidade da regra (`TARGETS[code].unit`: conta, ou cliente para `shared_identifier`):

| Estado | Quando | Texto na tela (proposta) |
| --- | --- | --- |
| `hit` | a unidade está no cenário que a regra persegue, no papel indicado (`TARGETS`) | "fraude plantada: anel (membro)" |
| `other_case` | não é `hit`, mas a unidade está em cenário de outro tipo, qualquer papel (a régua de `cross_hits`) | "em outro cenário: rajada" |
| `family` | nem um nem outro, e a conta divide endereço com outro cliente (a régua de `_families`) | "falso positivo: família no mesmo endereço" |
| `false_positive` | nenhum dos anteriores | "falso positivo" |
| `null` | o banco não tem gabarito (`ground_truth_cases` vazia) | sem selo |

O payload traz o estado, o `case_type` e o papel quando houver; o texto fica no front. O builder extrai as réguas do `report.py` para funções reutilizáveis em vez de duplicar o SQL, e o relatório continua idêntico (o `poe report` regenera o mesmo arquivo, que serve de teste de regressão). Na lista, o estado é calculado em lote para a página, não por linha.

Uma linha fixa no painel de detalhe deixa o contexto claro: "Dados sintéticos: o gerador sabe quais casos plantou, e o selo compara o alerta com esse gabarito."

### O grafo do alerta

Consulta nova, **separada de `q3_neighborhood.sql`**, em `src/nexus/alerts/` (ou o pacote que o builder escolher para "leitura de alertas"), com as arestas da Q3 (transferências `posted` sem a conta de sistema agregadas por par, `Owns`, `Uses`), mas devolvendo também as arestas.

**Identificador como nó** (decisão minha, no lugar da aresta `SharesIdentifier` cliente–cliente da Q3): um nó `Identifier` por grupo de identificador compartilhado (mesmo `type` e `value_hash`), ligado por `HasIdentifier` a cada cliente do grupo. É o mesmo desenho do dispositivo (um nó central com os clientes em volta), o que deixa o compartilhamento visível no grafo e distingue telefone de e-mail. O `id` do nó vem do menor `customer_identifiers.id` do grupo, nunca do hash; o rótulo é só o tipo (`phone`, `email`, `address`, `ip`). Só entram grupos com dois ou mais clientes.

- **Sementes:** a conta do alerta e os elementos das evidências (as contas e transferências do anel, as transferências da rajada ou do smurfing, o dispositivo ou identificador compartilhado e as outras contas do grupo).
- **Expansão:** 1 salto a partir das sementes (decisão minha). Com sementes já cobrindo o anel inteiro, 1 salto mostra o entorno sem o grafo explodir; partir só da conta e ir a 3 saltos para alcançar um anel de 6 explodiria no `small`.
- **Teto:** 150 nós (decisão minha). As sementes entram sempre; os vizinhos entram por ordem estável (tipo, depois id) até o teto, e `truncated` vira `true`. O front mostra "mostrando 150 de N" quando truncado.
- **Destaque:** `highlight = true` nas sementes e nas arestas entre sementes que pertencem à evidência (as transferências do anel, as arestas `Uses` do dispositivo compartilhado).
- **Rótulos:** contas pelos 8 primeiros caracteres do UUID; clientes idem; dispositivos `device #id`; identificadores pelo tipo; nunca hash.

O builder decide se monta a vizinhança numa CTE recursiva de profundidade 1 ou em consultas diretas: com 1 salto, uma CTE recursiva não é obrigatória, e consultas simples podem ser mais legíveis.

### A tela

Uma página, layout do mockup escolhido (lista à esquerda ~45%, detalhe à direita). Ao abrir, a lista carrega sem filtro e o primeiro alerta `circular_transfer` não é pré-selecionado: o painel da direita começa com um texto curto do que o projeto é e o convite para escolher um alerta (decisão minha, ajuda quem abre sem o GIF).

- Cores de severidade e de destaque consistentes entre a lista e o grafo; layout `cose` do Cytoscape, que já vem no pacote.
- Valores em reais formatados no front a partir dos centavos (ADR-002).
- Sem estado na URL (decisão minha): a página é uma demonstração, não uma ferramenta.
- Estados vazios: banco sem alertas mostra "rode `poe demo`" em vez de uma lista vazia muda.
- Visual sóbrio e legível (texto do corpo ≥ 14 px). O builder pode usar a skill `impeccable` para o acabamento.

### Preparo e execução

- **`poe demo`** (nova tarefa): `nexus seed --profile small --seed 42 --reset` e `nexus detect`, sem regravar o relatório. Depois, `poe api` e abrir `http://localhost:8000`.
- O README ganha esses dois passos na seção da Fase 7.

### GIF

- **Script** `scripts/demo_gif.py` (ou `benchmarks/`-like, à escolha do builder), rodado à mão com a API no ar: Playwright em Python abre a página num viewport fixo (por exemplo 1280×720), segue o roteiro e grava; a gravação vira GIF.
- **Roteiro** (proposta aceita pelo usuário): abre a tela, clica em `circular_transfer` na faixa, escolhe um alerta com selo `hit` e o anel aparece no grafo; depois clica em `shared_device` na faixa e escolhe um alerta com selo `family` (ou `false_positive`, se não houver), um caso em que a regra erra. O script escolhe esses alertas pela API (primeiro alerta do estado pedido, na ordem da lista), não por id fixo, para sobreviver a mudanças no gerador. Alvo: 15 a 20 s.
- **Dependências** num grupo `demo` do `pyproject.toml`, fora do `dev` e da CI. O builder escolhe como converter vídeo em GIF sem exigir binário instalado à parte (por exemplo `imageio-ffmpeg`, que traz o ffmpeg, ou quadros do Playwright montados com Pillow) e mantém o arquivo abaixo de ~5 MB para o README carregar bem.
- O GIF gerado entra versionado em `docs/demo.gif`.

### Testes

- **Integração** (MySQL de teste, padrão de `tests/integration/test_api_queries.py`): cada rota nova, com filtros, cursor (inclusive cursor inválido e de outro tipo), 404, e as regras de exposição: nenhuma resposta contém hash ou `id` interno de conta ou transferência. O grafo: sementes e destaque de um anel montado por fábrica, teto e `truncated`, conta de sistema fora, nó `Identifier` sem hash. O selo: um caso de cada estado montado por fábrica, inclusive a unidade cliente do `shared_identifier`, e o `report.py` regenerando o mesmo `precision-recall.md` depois da extração das réguas.
- **Unidade:** a montagem das evidências legíveis e do grafo a partir de linhas (se o builder separar essas funções do SQL).
- **Front:** sem teste automatizado (troca aceita na abordagem A). `GET /` e os estáticos têm teste de que respondem 200 com o tipo certo. O script do GIF serve de verificação manual do fluxo inteiro.

## O que fica com o builder

- O nome e a divisão do pacote de leitura de alertas e dos modelos Pydantic.
- Consultas diretas ou CTE para a vizinhança de 1 salto, e os índices que o `EXPLAIN` pedir (sem mudar o schema sem ADR).
- A estrutura do JS e do CSS, as cores e os textos curtos da tela.
- A ferramenta de conversão do GIF, dentro das restrições acima.
- Se `/rules` precisa de cache, medido no `small`.

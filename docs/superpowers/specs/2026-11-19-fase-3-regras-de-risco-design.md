# Fase 3 — Regras de risco, alertas e relatório de precisão/recall (design)

**Data:** 2026-11-19 · **Spec:** [`spec.md`](../../../spec.md) §6 Módulo C, §8, §9 (benchmark 6), §12 · **Base:** Fase 2 (branch `fase-2-api`, PR #2)

## Intenção

Portfólio para vaga de MySQL + Python. A Fase 3 é a parte analítica: mostra SQL de verdade no MySQL 8 (window functions com `RANGE INTERVAL`, CTE recursiva, agregações por janela, self-joins) e, principalmente, **mede** a qualidade da detecção contra o *ground truth* plantado pelo gerador. Um relatório honesto de precisão e recall — inclusive onde a regra erra — vale mais do que números perfeitos.

## Objetivos

- Cinco regras em SQL, orquestradas em Python, que gravam alertas com evidências.
- Reexecução idempotente (mesma regra/versão/conta/janela não duplica).
- Relatório versionado de precisão e recall por regra, com sensibilidade a limites.

## Não objetivos

- Fila de jobs (vem numa etapa própria logo depois desta fase; as regras devem ser chamáveis como função para virarem jobs sem reescrita).
- Endpoints de alertas na API e fluxo de investigação (mudar `status` do alerta).
- Benchmarks de desempenho das regras (Fase 4); comparação com GQL (Fase 6).

## Anti-objetivos

- Limites calibrados exatamente pelos parâmetros do gerador para obter recall de 100%. Os limites são escolhidos por critério de domínio, justificados, e o relatório mostra como precisão e recall variam com eles.
- Esconder falsos positivos: as famílias legítimas (endereço e dispositivo compartilhados) devem aparecer no relatório como fonte de erro.
- Apresentar alertas como prova de fraude (spec: alertas são sinais para investigação).

## Restrições

- Tudo da Fase 1/2: Python 3.12, SQLAlchemy 2.0 Core síncrono, MySQL 8.4, mypy strict, Ruff, testes de integração contra MySQL real (Testcontainers), verificação sem `rtk`, toda verificação nova vista falhando uma vez.
- Tabelas existentes: `risk_rules` (`code`, `version`, `description`, `params` JSON, `is_active`; único `(code, version)`), `risk_alerts` (`rule_id`, `account_id`, `window_start`, `window_end`, `severity` low/medium/high, `status`; único `(rule_id, account_id, window_start)`), `alert_evidence` (`alert_id`, `evidence_type` transfer/account/device/identifier/path, `ref_id`, `details` JSON). Mudanças de schema só por migration Alembic com `alembic check` verde.
- *Ground truth*: `ground_truth_cases` (`case_type` cycle/smurfing/burst/shared_device/shared_identifier, janela) e `ground_truth_case_accounts` (`role` member/collector/source/actor).
- As regras consideram só transferências `posted`, exceto onde dito.

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
| --- | --- | --- |
| **A. Regras primeiro, fila depois** — `nexus detect` roda as regras; a fila vem em etapa própria antes da Fase 4 | Entregas menores e testáveis isoladamente; a fila ainda entra no "projeto apresentável" | **Escolhida** pelo usuário |
| B. Fila e regras juntas | Mesmo resultado, fase com o dobro do tamanho e uma só revisão | Descartada |
| C. Fila só na Fase 5 (spec original) | Fase 4 "apresentável" sairia sem a fila | Descartada |

## Decisões

### Arquitetura

- Cada regra é uma **consulta pura** `detect(conn, params, period) -> list[Hit]`: não grava nada. A gravação de alertas e evidências é uma etapa separada. Isso permite reusar a mesma consulta no relatório (varredura de limites) sem escrever no banco e virar job depois sem reescrita.
- Catálogo de regras no código (código, versão, descrição, parâmetros padrão). `nexus detect` sincroniza `risk_rules`: insere a versão do catálogo se não existir, com `is_active = 1`, e marca `is_active = 0` nas versões anteriores do mesmo código. Mudar um parâmetro padrão exige nova versão; alertas antigos continuam ligados à versão que os gerou.
- `nexus detect --from --to [--rule CODE]` roda as regras ativas sobre o período `[from, to)` e imprime quantos alertas novos cada regra gerou.

### As regras

| Código | Técnica | Cenário alvo | Entidade alertada | Limite padrão (proposta) |
| --- | --- | --- | --- | --- |
| `high_frequency` | window function `COUNT(*) OVER (PARTITION BY source ORDER BY created_at RANGE INTERVAL 1 HOUR PRECEDING)` | `burst` (`actor`) | conta de origem | ≥ 20 envios em 1 h |
| `destination_concentration` | agregação por destino e janela de 24 h, contando origens distintas | `smurfing` (`collector`) | conta de destino | ≥ 8 origens distintas em 24 h |
| `circular_transfer` | CTE recursiva com caminho acumulado, profundidade 3 a 6, cada passo posterior ao anterior e todo o anel dentro de 72 h, voltando à conta inicial | `cycle` (`member`) | cada conta do anel | anel de 3 a 6 contas em 72 h |
| `shared_device` | self-join em `account_devices` (mesmo dispositivo, clientes diferentes) | `shared_device` (`member`) | cada conta que usa o dispositivo | ≥ 3 clientes distintos no mesmo dispositivo |
| `shared_identifier` | self-join em `customer_identifiers` (mesmo `type` e `value_hash`, clientes diferentes) | `shared_identifier` (`member`) | contas dos clientes envolvidos | ≥ 3 clientes distintos com o mesmo identificador |

Os limites padrão são critério de domínio, não os parâmetros do gerador; o relatório os justifica e mostra a sensibilidade. As famílias legítimas (2–3 clientes com mesmo endereço e dispositivo) devem produzir falsos positivos nas duas regras de compartilhamento quando têm 3 membros — isso é esperado e vai para o relatório.

### Conta `system`

A conta `system` (id 1) é interna: origina o depósito inicial de todas as contas e os aportes. Transferências em que ela é origem ou destino são **excluídas** de todas as regras (senão o depósito inicial, ~2 400 envios no mesmo instante, dispararia `high_frequency` e a conta seria uma "origem" em toda concentração). A exclusão é declarada no relatório; não é um falso positivo escondido, porque a conta não pertence a um cliente.

### Período, gatilho e janela do alerta

- **Regras de transferência** (`high_frequency`, `destination_concentration`, `circular_transfer`): o **fato gatilho** precisa estar em `[from, to)`; a janela de cálculo pode olhar para trás de `from` (1 h, 24 h e 72 h). O gatilho é o envio que faz a contagem atingir o limite, a transferência recebida que faz o destino atingir o limite, e a transferência que **fecha** o anel. Assim, rodar o período inteiro ou fatias consecutivas dele produz os mesmos alertas.
- **Regras de compartilhamento** (`shared_device`, `shared_identifier`): avaliam o estado **acumulado até `to`** (vínculos com `first_seen_at`/`created_at` < `to`), ignorando `from`. Vínculos criados antes do início da simulação (famílias, contas antigas) contam. O gatilho é o vínculo mais recente que fez o grupo atingir o limite.
- `window_start` é o **dia UTC** (meia-noite) do fato gatilho — pode ser anterior a `from` nas regras de compartilhamento. `window_end` = `window_start` + 1 dia. No máximo um alerta por regra, conta e dia.
- Gravação com `INSERT ... ON DUPLICATE KEY UPDATE` sem efeito (ou equivalente) na chave única `(rule_id, account_id, window_start)`; evidências gravadas só para alertas novos. Reexecutar o mesmo período não muda contagens.
- Severidade por regra, crescente com o quanto o limite foi excedido (critério deixado a quem implementa, documentado no código).

### Evidências

- `high_frequency` e `destination_concentration`: as transferências da janela (`transfer`, até 50 por alerta) e um resumo em `details` (contagem, soma, origens distintas).
- `circular_transfer`: um `path` com a sequência ordenada de contas e transferências em `details`.
- `shared_device`: o `device`; `shared_identifier`: o `identifier` (tipo e id da linha; nunca valor em claro).
- Em ambas as regras de compartilhamento, `details` lista as outras contas/clientes do grupo.

### Relatório de precisão e recall

- `nexus report` lê o banco já carregado (não apaga nada) e gera `docs/results/precision-recall.md`. Os números principais vêm dos **alertas gravados** das versões ativas; a sensibilidade vem da consulta pura. A tarefa `uv run poe report` reproduz o arquivo versionado: `nexus seed --profile small --seed 42 --reset`, `nexus detect` sobre o período inteiro e `nexus report`. Mesma seed, mesmo arquivo (sem carimbo de data/hora no conteúdo).
- Unidade de medida: a entidade sobre a qual a regra raciocina — **conta** para as quatro regras de conta; **cliente** para `shared_identifier` (contas alertadas e contas do *ground truth* são mapeadas para seus clientes).
- Cada regra é comparada só com seu cenário alvo e o papel alvo da tabela acima:
  - precisão = entidades alertadas que estão no cenário alvo ÷ entidades alertadas;
  - recall = entidades do cenário alvo alertadas ÷ entidades do cenário alvo.
- Tabela de sensibilidade: para cada regra, 3 a 4 valores do limite principal, com precisão e recall de cada um, calculados com a consulta pura (sem gravar alertas).
- Seção de análise: por que cada regra erra (ex.: famílias nas regras de compartilhamento; o aporte que antecede cada cenário, decisão da Fase 1), e o aviso de que alertas são sinais para investigação.
- Alertas que acertam *outro* tipo de cenário são listados à parte (informativo), não contam como acerto.

### Testes

- Por regra: dados construídos à mão com um caso positivo, um negativo logo abaixo do limite e um caso de borda da janela (ex.: 20 envios em 61 minutos não disparam).
- CTE recursiva: anel de 3 e de 6 contas detectados; anel de 7 não; sequência fora de ordem temporal não; anel que passa de 72 h não; ciclos com repetição de conta no meio não explodem.
- Idempotência: rodar `detect` duas vezes no mesmo período mantém contagens de alertas e evidências; nova versão de regra gera alertas próprios.
- Relatório: cálculo de precisão/recall em *ground truth* construído à mão (valores exatos); geração do relatório no perfil `tiny` sem erro.

## Deixado para quem implementa

- Formato exato de `Hit`, organização dos módulos (ex.: `nexus.risk`), severidade por regra, layout do relatório.
- Índices adicionais, se `EXPLAIN` mostrar que as regras varrem tabelas inteiras sem necessidade (por migration).
- Os valores exatos da varredura de sensibilidade, desde que incluam o padrão e valores acima e abaixo.

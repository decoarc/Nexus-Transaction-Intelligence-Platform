# Precisão e recall das regras de risco

> Gerado por `uv run poe report`: seed do perfil `small`, detecção sobre o período
> inteiro e este relatório. Mesma seed, mesmo arquivo.
>
> Alertas são sinais para investigação, não prova de fraude.

## Dados

- Seed: 42
- Clientes: 2000
- Contas de cliente: 2375
- Transferências: 12856
- Período analisado (UTC): 2026-01-01 00:02 a 2026-01-30 23:56
- Cenários plantados: burst (5), cycle (5), shared_device (5), shared_identifier (5), smurfing (5)

## Resultado

Unidade: conta (cliente em `shared_identifier`, porque o identificador é do cliente).
Cada regra é comparada só com o cenário que ela persegue, no papel indicado.

| Regra | Versão | Técnica | Cenário (papel) | Alertados | VP | Relevantes | Precisão | Recall |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `high_frequency` | 1 | window function `COUNT(*) OVER (... RANGE INTERVAL ... PRECEDING)` | burst (actor) | 5 | 5 | 5 | 100,0% | 100,0% |
| `destination_concentration` | 1 | origens distintas em 24 h (subconsulta correlacionada) | smurfing (collector) | 5 | 5 | 5 | 100,0% | 100,0% |
| `circular_transfer` | 1 | CTE recursiva com caminho acumulado e limite de profundidade | cycle (member) | 27 | 27 | 27 | 100,0% | 100,0% |
| `shared_device` | 1 | self-join em `account_devices` + `ROW_NUMBER()` | shared_device (member) | 56 | 18 | 18 | 32,1% | 100,0% |
| `shared_identifier` | 1 | self-join em `customer_identifiers` + `ROW_NUMBER()` | shared_identifier (member) | 61 | 23 | 23 | 37,7% | 100,0% |

## Sensibilidade

Mesma consulta, com o limite principal trocado (nada é gravado). O valor em negrito é o
padrão da versão ativa.

### `high_frequency` — `min_count`

| Valor | Alertados | Precisão | Recall |
| --- | --- | --- | --- |
| 10 | 5 | 100,0% | 100,0% |
| 15 | 5 | 100,0% | 100,0% |
| **20** | 5 | 100,0% | 100,0% |
| 30 | 5 | 100,0% | 100,0% |

### `destination_concentration` — `min_sources`

| Valor | Alertados | Precisão | Recall |
| --- | --- | --- | --- |
| 5 | 5 | 100,0% | 100,0% |
| **8** | 5 | 100,0% | 100,0% |
| 12 | 4 | 100,0% | 80,0% |

### `circular_transfer` — `max_hours`

| Valor | Alertados | Precisão | Recall |
| --- | --- | --- | --- |
| 24 | 10 | 100,0% | 37,0% |
| 48 | 27 | 100,0% | 100,0% |
| **72** | 27 | 100,0% | 100,0% |

### `shared_device` — `min_customers`

| Valor | Alertados | Precisão | Recall |
| --- | --- | --- | --- |
| 2 | 77 | 23,4% | 100,0% |
| **3** | 56 | 32,1% | 100,0% |
| 4 | 12 | 100,0% | 66,7% |

### `shared_identifier` — `min_customers`

| Valor | Alertados | Precisão | Recall |
| --- | --- | --- | --- |
| 2 | 83 | 27,7% | 100,0% |
| **3** | 61 | 37,7% | 100,0% |
| 4 | 23 | 100,0% | 100,0% |

## Acertos em outros cenários

Alertas que caem em contas de *outro* tipo de cenário (qualquer papel). Informativo: não
contam como acerto na tabela principal.

| Regra | Unidade | Outros cenários atingidos |
| --- | --- | --- |
| `high_frequency` | contas | — |
| `destination_concentration` | contas | — |
| `circular_transfer` | contas | — |
| `shared_device` | contas | cycle: 2, shared_identifier: 1, smurfing: 1 |
| `shared_identifier` | clientes | cycle: 2, shared_device: 1, smurfing: 1 |

## Por que as regras erram

- **Famílias legítimas.** O gerador cria famílias de 2 a 3 clientes que dividem endereço e dispositivo, fora do ground truth. Quando chegam a 3 clientes, disparam as regras de compartilhamento. Falsos positivos que são famílias (na unidade da tabela principal):
  - `shared_device`: 38 de 38 contas
  - `shared_identifier`: 38 de 38 clientes
- **Conta `system` excluída.** Ela origina o depósito inicial de todas as contas e os aportes; é interna e não pertence a um cliente, então nenhuma regra a considera.
- **Aporte antes de cada cenário.** Cada conta que age num cenário recebe um aporte da conta `system` de 1 a 6 h antes (decisão da Fase 1). As regras não usam esse sinal, mas uma regra simples de "aporte seguido de envio" o acharia; é um atalho a evitar.
- **Ruído com o mesmo formato.** Clientes comuns também fazem várias transferências seguidas ou recebem de várias origens; limites mais baixos aumentam o recall às custas da precisão (ver Sensibilidade).

## Limites desta medição

Os números acima medem as regras contra **dados sintéticos**, e o ruído do gerador é
mais calmo do que o de um banco real:

- Maior número de envios de uma conta em 1 h fora dos cenários: 2
- Maior número de origens distintas para uma conta em 24 h fora dos cenários: 4

Com picos assim, as regras de transferência separam os cenários do ruído com qualquer
limite razoável: precisão e recall de 100% aqui **não** indicam o desempenho em produção,
onde existem contas legítimas de alto volume (empresas, folha de pagamento, lojistas) que
geram falsos positivos nessas regras. Um gerador com esses perfis é o próximo passo para
uma medição mais exigente. Já as regras de compartilhamento mostram o problema real: as
famílias derrubam a precisão, e subir o limite troca precisão por recall.

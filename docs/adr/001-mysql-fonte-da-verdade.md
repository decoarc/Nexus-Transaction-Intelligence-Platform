# ADR-001 — MySQL como fonte da verdade; BigQuery derivado e opcional

**Status:** aceito · **Data:** 2026-11-19

## Contexto
O projeto mostra competência em sistemas transacionais com MySQL e Python, e usa o BigQuery Graph para análise de redes. Duas fontes da verdade gerariam conflitos de consistência, e exigir uma conta GCP impediria um avaliador de rodar o projeto.

## Decisão
- Toda escrita acontece no MySQL. O BigQuery recebe uma cópia derivada, que pode ser reconstruída a qualquer momento.
- O núcleo (API, regras, gerador, testes) roda só com `docker compose`, sem credenciais GCP.
- Os resultados das consultas GQL e dos benchmarks ficam versionados em `docs/results/`.

## Consequências
- A sincronização é unidirecional (MySQL → BigQuery), e por isso `transfers` e `ledger_entries` são append-only (ADR-003).
- A análise de grafos tem atraso igual ao intervalo de sincronização, o que é aceitável para investigação.

# ADR-002 — Valores monetários em centavos (`BIGINT`)

**Status:** aceito · **Data:** 2026-11-19

## Contexto
`FLOAT`/`DOUBLE` não representam decimais com exatidão. `DECIMAL(19,4)` é exato, mas em Python vira `Decimal`, e misturar `Decimal` com `float` é uma fonte comum de erro.

## Decisão
Todo valor monetário é um `BIGINT` em centavos (colunas `*_cents`) e um `int` em Python. Há uma moeda só no MVP (BRL).

## Consequências
- A aritmética é exata e rápida, e somas no SQL não perdem precisão.
- A formatação para exibição (`/ 100`) fica só na borda da aplicação.
- Para várias moedas, seria preciso uma coluna `currency` e o fator de cada moeda (fora do escopo).

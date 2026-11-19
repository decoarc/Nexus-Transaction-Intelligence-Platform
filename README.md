# Nexus — Transaction Intelligence Platform

[![CI](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/actions/workflows/ci.yml)

Plataforma de inteligência transacional com Python e MySQL, com BigQuery Graph como camada analítica opcional. Veja a [spec](spec.md).

## Pré-requisitos

- Docker (Docker Desktop no Windows)
- [uv](https://docs.astral.sh/uv/)

## Como rodar

```bash
cp .env.example .env          # ajuste NEXUS_PII_PEPPER
docker compose up -d          # MySQL 8.4
uv sync
uv run poe migrate            # aplica as migrations
uv run poe seed               # gera e carrega o perfil "small"
uv run poe check              # lint, formatação, tipos e testes
```

## Dados sintéticos

`nexus seed --profile {tiny,small,medium,large} --seed 42 [--reset]` gera clientes, contas, dispositivos e transferências de forma determinística (a mesma seed gera sempre os mesmos dados) e planta cenários suspeitos registrados em `ground_truth_cases`: anéis de transferência, smurfing, rajadas, dispositivo compartilhado e telefone compartilhado. Ao final, o comando confere os invariantes do ledger.

| Perfil | Clientes | Dias | Transferências | Carga (base, inserts em lotes) |
| ------ | -------- | ---- | -------------- | ------------------------------ |
| small  | 2 000    | 30   | ~12,7 mil      | ~3 s                           |

A comparação de estratégias de carga (`executemany` × `LOAD DATA`) fica para os benchmarks da Fase 4.

# Nexus — Transaction Intelligence Platform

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

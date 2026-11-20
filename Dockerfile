FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependências primeiro, para o cache de camadas sobreviver a mudanças no código.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --system --uid 10001 nexus
USER nexus

EXPOSE 8000
CMD ["/app/.venv/bin/uvicorn", "nexus.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

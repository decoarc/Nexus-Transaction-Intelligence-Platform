"""Ponto de entrada do uvicorn: `uvicorn nexus.api.main:app`."""

from nexus.api.app import create_app
from nexus.api.logging import configure_logging

configure_logging()
app = create_app()

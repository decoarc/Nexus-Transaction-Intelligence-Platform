import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text

from nexus.db.engine import make_engine
from nexus.db.schema import metadata

os.environ.setdefault("NEXUS_PII_PEPPER", "pepper-de-teste-0123456789")

ROOT = Path(__file__).resolve().parents[1]
MYSQL_IMAGE = "mysql:8.4"


@pytest.fixture(scope="session")
def mysql_url() -> Iterator[str]:
    from testcontainers.community.mysql import MySqlContainer

    container = MySqlContainer(
        MYSQL_IMAGE, username="nexus", password="nexus", dbname="nexus"
    ).with_volume_mapping(str(ROOT / "docker" / "mysql" / "conf.d"), "/etc/mysql/conf.d", "ro")
    # Em hosts Windows o bind mount fica world-writable e o MySQL ignora o .cnf; a flag garante
    # o local_infile mesmo assim.
    container.with_command("--local-infile=1")
    with container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(3306)
        yield f"mysql+pymysql://nexus:nexus@{host}:{port}/nexus"


@pytest.fixture(scope="session")
def engine(mysql_url: str, alembic_config: Config) -> Iterator[Engine]:
    command.upgrade(alembic_config, "head")
    eng = make_engine(mysql_url)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def alembic_config(mysql_url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "src" / "nexus" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", mysql_url)
    return cfg


@pytest.fixture
def clean_db(engine: Engine) -> Engine:
    """Esvazia todas as tabelas de dados antes do teste."""
    with engine.begin() as c:
        c.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in reversed(metadata.sorted_tables):
            c.execute(text(f"TRUNCATE TABLE `{table.name}`"))
        c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    return engine

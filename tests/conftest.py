import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from nexus.db.engine import make_engine

os.environ.setdefault("NEXUS_PII_PEPPER", "pepper-de-teste-0123456789")

ROOT = Path(__file__).resolve().parents[1]
MYSQL_IMAGE = "mysql:8.4"


@pytest.fixture(scope="session")
def mysql_url() -> Iterator[str]:
    from testcontainers.community.mysql import MySqlContainer

    container = MySqlContainer(
        MYSQL_IMAGE, username="nexus", password="nexus", dbname="nexus"
    ).with_volume_mapping(str(ROOT / "docker" / "mysql" / "conf.d"), "/etc/mysql/conf.d", "ro")
    with container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(3306)
        yield f"mysql+pymysql://nexus:nexus@{host}:{port}/nexus"


@pytest.fixture(scope="session")
def engine(mysql_url: str) -> Iterator[Engine]:
    eng = make_engine(mysql_url)
    yield eng
    eng.dispose()

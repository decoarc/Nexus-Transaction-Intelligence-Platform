import pytest
from sqlalchemy import Engine, text

pytestmark = pytest.mark.integration


def test_server_is_mysql_84_strict_utf8mb4(engine: Engine) -> None:
    with engine.connect() as c:
        version = c.scalar(text("SELECT VERSION()"))
        sql_mode = c.scalar(text("SELECT @@SESSION.sql_mode"))
        charset = c.scalar(text("SELECT @@character_set_server"))
        tz = c.scalar(text("SELECT @@SESSION.time_zone"))
    assert str(version).startswith("8.4")
    assert "STRICT_TRANS_TABLES" in str(sql_mode)
    assert charset == "utf8mb4"
    assert tz == "+00:00"

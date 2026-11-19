import pytest
from pydantic import ValidationError

from nexus.config import Settings


def test_settings_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_DATABASE_URL", "mysql+pymysql://u:p@h:1/db")
    monkeypatch.setenv("NEXUS_PII_PEPPER", "x" * 16)
    s = Settings()
    assert s.database_url == "mysql+pymysql://u:p@h:1/db"
    assert s.pii_pepper.get_secret_value() == "x" * 16


def test_short_pepper_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_PII_PEPPER", "curto")
    with pytest.raises(ValidationError):
        Settings()

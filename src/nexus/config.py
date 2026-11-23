from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida de variáveis de ambiente com prefixo NEXUS_ (ou de .env)."""

    model_config = SettingsConfigDict(env_prefix="NEXUS_", env_file=".env", extra="ignore")

    database_url: str = "mysql+pymysql://nexus:nexus@127.0.0.1:3306/nexus"
    pii_pepper: SecretStr = Field(min_length=16)
    bq_project: str | None = None
    bq_dataset: str = "nexus"
    bq_location: str = "US"
    bq_max_bytes_billed: int = 10_000_000_000


@lru_cache
def get_settings() -> Settings:
    return Settings()

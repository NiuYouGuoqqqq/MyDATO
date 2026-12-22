from functools import cached_property

from .catalog.schema import TABLES

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DATA_AGENT_DB_", frozen=True, extra="ignore", hide_input_in_errors=True)

    host: str = "127.0.0.1"
    port: int = Field(default=3306, ge=1, le=65535)
    user: str = Field(min_length=1)
    password: SecretStr
    database: str = Field(min_length=1)
    max_rows: int = Field(default=100, ge=1, le=10000)
    timeout_seconds: int = Field(default=5, ge=1, le=60)
    allowed_columns: dict[str, set[str]] = Field(
        default_factory=lambda: {name: set(cols) for name, cols in TABLES.items()}
    )
    catalog_ttl_seconds: int = Field(default=300, ge=0)

    @cached_property
    def catalog(self):
        from data_agent.catalog.mysql import MySQLCatalog
        return MySQLCatalog(self)


class ModelSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", str_strip_whitespace=True,
                                      hide_input_in_errors=True)

    openai_api_key: SecretStr = Field(min_length=1)
    data_agent_model: str = Field(min_length=1)
    openai_base_url: str | None = None


class MemorySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DATA_AGENT_MEMORY_", extra="ignore",
                                      hide_input_in_errors=True)
    user: str | None = Field(default=None, min_length=1)
    password: SecretStr | None = Field(default=None, min_length=1)
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    database: str = "dataagent_memory"

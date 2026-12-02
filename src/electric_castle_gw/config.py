"""Application settings.

Sources, highest precedence first: explicit keyword arguments, ``ECG_``-prefixed environment
variables (``__`` separates nested keys), a TOML file, built-in defaults.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

CONFIG_FILE_ENV = "ECG_CONFIG_FILE"
DEFAULT_CONFIG_FILE = Path("gateway.toml")


class ConfigError(Exception):
    """Raised when the configuration cannot be loaded."""


class PublicListenerSettings(BaseModel):
    """Listener for the inference APIs (/v1/*, /mcp)."""

    model_config = {"extra": "forbid"}

    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    openapi_enabled: bool = True


class AdminListenerSettings(BaseModel):
    """Listener for the admin API (/admin/*)."""

    model_config = {"extra": "forbid"}

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = Field(default=8001, ge=1, le=65535)
    openapi_enabled: bool = True
    api_key: SecretStr = SecretStr("")


class LoggingSettings(BaseModel):
    model_config = {"extra": "forbid"}

    level: Literal["debug", "info", "warning", "error"] = "info"
    format: Literal["json", "console"] = "json"


class DatabaseSettings(BaseModel):
    model_config = {"extra": "forbid"}

    url: str = ""
    auto_migrate: bool = True


class SecuritySettings(BaseModel):
    model_config = {"extra": "forbid"}

    encryption_key: SecretStr = Field(
        default=SecretStr(""),
        description="Fernet key for upstream secrets; generated into data_dir when empty.",
    )


class AuthSettings(BaseModel):
    model_config = {"extra": "forbid"}

    cache_ttl_s: float = Field(default=30.0, ge=0)


class UpstreamSettings(BaseModel):
    model_config = {"extra": "forbid"}

    timeout_s: float = Field(default=120.0, gt=0)


class McpSettings(BaseModel):
    model_config = {"extra": "forbid"}

    max_tool_iterations: int = Field(default=8, ge=1)
    tool_cache_ttl_s: float = Field(default=60.0, ge=0)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ECG_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    data_dir: Path = Path("~/.local/share/electric_castle_gw")
    public: PublicListenerSettings = PublicListenerSettings()
    admin: AdminListenerSettings = AdminListenerSettings()
    logging: LoggingSettings = LoggingSettings()
    database: DatabaseSettings = DatabaseSettings()
    security: SecuritySettings = SecuritySettings()
    auth: AuthSettings = AuthSettings()
    upstream: UpstreamSettings = UpstreamSettings()
    mcp: McpSettings = McpSettings()

    @field_validator("data_dir")
    @classmethod
    def _expand_data_dir(cls, value: Path) -> Path:
        return value.expanduser()

    @model_validator(mode="after")
    def _listeners(self) -> Self:
        if self.admin.enabled:
            if (self.admin.host, self.admin.port) == (self.public.host, self.public.port):
                raise ValueError("public and admin listeners must use different addresses")
            if not self.admin.api_key.get_secret_value():
                raise ValueError("admin.api_key is required when the admin listener is enabled")
        return self

    @property
    def database_url(self) -> str:
        """Configured database URL, or a SQLite file inside ``data_dir``."""
        if self.database.url:
            return self.database.url
        return f"sqlite+aiosqlite:///{self.data_dir / 'gateway.db'}"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, env_settings, TomlConfigSettingsSource(settings_cls))


def resolve_config_file(config_file: Path | None = None) -> tuple[Path, bool]:
    """Return the TOML path to read and whether it was requested explicitly."""
    if config_file is not None:
        return config_file.expanduser(), True
    from_env = os.environ.get(CONFIG_FILE_ENV)
    if from_env:
        return Path(from_env).expanduser(), True
    return DEFAULT_CONFIG_FILE, False


def load_settings(config_file: Path | None = None) -> Settings:
    """Load settings, reading the TOML file from ``config_file``, ``ECG_CONFIG_FILE`` or the CWD.

    An explicitly requested file must exist; the default file is optional.
    """
    path, explicit = resolve_config_file(config_file)
    if explicit and not path.is_file():
        raise ConfigError(f"configuration file not found: {path}")

    bound: type[Settings] = type(
        "Settings",
        (Settings,),
        {"model_config": SettingsConfigDict(**{**Settings.model_config, "toml_file": path})},
    )
    return bound()

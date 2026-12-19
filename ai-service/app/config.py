from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def validate_ai_database_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError("must use PostgreSQL with the psycopg driver")
    if unquote(parsed.path.lstrip("/")) != "ai_db":
        raise ValueError("must connect only to the ai_db database")
    if not parsed.hostname or not parsed.username:
        raise ValueError("must include a database host and dedicated database role")
    return value


def sqlalchemy_database_url(value: str) -> str:
    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+psycopg://", 1)
    return value


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    ai_database_url: str

    @field_validator("ai_database_url")
    @classmethod
    def database_is_ai_db(cls, value: str) -> str:
        return validate_ai_database_url(value)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    service_name: str = Field(default="ai-service", validation_alias="AI_SERVICE_NAME")
    service_version: str = Field(default="0.1.0", validation_alias="AI_SERVICE_VERSION")
    ai_environment: Literal["development", "test", "production"] = "development"
    ai_database_url: str
    jwt_public_key_path: Path
    jwt_issuer: str
    jwt_audience: str
    ai_log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    ai_port: int = Field(default=8000, ge=1, le=65535)
    db_connect_timeout_seconds: int = Field(
        default=2,
        ge=1,
        le=30,
        validation_alias="AI_DB_CONNECT_TIMEOUT_SECONDS",
    )

    @field_validator("ai_database_url")
    @classmethod
    def database_is_ai_db(cls, value: str) -> str:
        return validate_ai_database_url(value)


def get_database_url(env_file: str | Path | None = ROOT_ENV_FILE) -> str:
    try:
        return DatabaseSettings(_env_file=env_file).ai_database_url  # type: ignore[call-arg]
    except ValidationError:
        raise RuntimeError(
            "Invalid AI service configuration: AI_DATABASE_URL is missing or invalid"
        ) from None


_ENV_NAMES = {
    "ai_database_url": "AI_DATABASE_URL",
    "jwt_public_key_path": "JWT_PUBLIC_KEY_PATH",
    "jwt_issuer": "JWT_ISSUER",
    "jwt_audience": "JWT_AUDIENCE",
}


@lru_cache(maxsize=1)
def get_settings(env_file: str | Path | None = ROOT_ENV_FILE) -> Settings:
    try:
        settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    except ValidationError as error:
        names = sorted(
            {
                _ENV_NAMES.get(str(issue["loc"][0]), str(issue["loc"][0]).upper())
                for issue in error.errors()
            }
        )
        raise RuntimeError(
            "Invalid AI service configuration; missing or invalid: " + ", ".join(names)
        ) from None

    try:
        if not settings.jwt_public_key_path.is_file():
            raise OSError
        settings.jwt_public_key_path.read_text(encoding="utf-8")
    except OSError:
        raise RuntimeError(
            "Invalid AI service configuration: JWT_PUBLIC_KEY_PATH must point "
            "to a readable public key file"
        ) from None
    return settings

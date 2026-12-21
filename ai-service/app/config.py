from functools import lru_cache
from math import isclose
from os import getpid
from pathlib import Path
from socket import gethostname
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFAULT_EVENT_SCHEMA_DIR = Path(__file__).resolve().parents[2] / "contracts" / "events"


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
    rabbitmq_url: str | None = Field(default=None, validation_alias="RABBITMQ_URL")
    rabbitmq_user: str = Field(default="auction", validation_alias="RABBITMQ_USER")
    rabbitmq_password: str = Field(default="", validation_alias="RABBITMQ_PASSWORD")
    rabbitmq_host: str = Field(default="localhost", validation_alias="RABBITMQ_HOST")
    rabbitmq_port: int = Field(default=5672, ge=1, le=65535, validation_alias="RABBITMQ_PORT")
    ai_consumer_enabled: bool = Field(default=True, validation_alias="AI_CONSUMER_ENABLED")
    ai_consumer_allow_demo: bool | None = Field(
        default=None,
        validation_alias="AI_CONSUMER_ALLOW_DEMO",
    )
    ai_consumer_queue: str = Field(
        default="queue.ai.events",
        validation_alias="AI_CONSUMER_QUEUE",
    )
    ai_consumer_exchange: str = Field(
        default="auction_exchange",
        validation_alias="AI_CONSUMER_EXCHANGE",
    )
    ai_consumer_routing_keys: list[str] = Field(
        default_factory=lambda: [
            "auction.started",
            "bid.placed",
            "auction.ended",
        ],
        validation_alias="AI_CONSUMER_ROUTING_KEYS",
    )
    ai_consumer_prefetch: int = Field(
        default=10,
        ge=1,
        le=100,
        validation_alias="AI_CONSUMER_PREFETCH",
    )
    ai_consumer_retry_count: int = Field(
        default=3,
        ge=0,
        le=10,
        validation_alias="AI_CONSUMER_RETRY_COUNT",
    )
    ai_consumer_retry_ttl_ms: int = Field(
        default=5000,
        ge=1,
        validation_alias="AI_CONSUMER_RETRY_TTL_MS",
    )
    ai_event_schema_dir: Path = Field(
        default=DEFAULT_EVENT_SCHEMA_DIR,
        validation_alias="AI_EVENT_SCHEMA_DIR",
    )
    auction_service_url: str = Field(
        default="http://auction-service:3003",
        validation_alias="AUCTION_SERVICE_URL",
    )
    product_service_url: str = Field(
        default="http://product-service:3002",
        validation_alias="PRODUCT_SERVICE_URL",
    )
    ai_auction_page_size: int = Field(
        default=100,
        ge=1,
        le=100,
        validation_alias="AI_AUCTION_PAGE_SIZE",
    )
    ai_source_timeout_seconds: float = Field(
        default=3,
        ge=0.1,
        validation_alias="AI_SOURCE_TIMEOUT_SECONDS",
    )
    ai_source_retry_count: int = Field(
        default=2,
        ge=0,
        le=10,
        validation_alias="AI_SOURCE_RETRY_COUNT",
    )
    ai_source_retry_backoff_seconds: float = Field(
        default=1,
        ge=0,
        validation_alias="AI_SOURCE_RETRY_BACKOFF_SECONDS",
    )
    ai_category_cache_ttl_seconds: float = Field(
        default=60,
        ge=1,
        validation_alias="AI_CATEGORY_CACHE_TTL_SECONDS",
    )
    ai_bootstrap_enabled: bool = Field(
        default=True,
        validation_alias="AI_BOOTSTRAP_ENABLED",
    )
    ai_bootstrap_interval_seconds: float = Field(
        default=300,
        ge=1,
        validation_alias="AI_BOOTSTRAP_INTERVAL_SECONDS",
    )
    ai_bootstrap_retry_backoff_seconds: float = Field(
        default=5,
        ge=1,
        validation_alias="AI_BOOTSTRAP_RETRY_BACKOFF_SECONDS",
    )
    ai_enrichment_enabled: bool = Field(
        default=True,
        validation_alias="AI_ENRICHMENT_ENABLED",
    )
    ai_enrichment_interval_seconds: float = Field(
        default=30,
        ge=1,
        validation_alias="AI_ENRICHMENT_INTERVAL_SECONDS",
    )
    ai_enrichment_retry_backoff_seconds: float = Field(
        default=5,
        ge=1,
        validation_alias="AI_ENRICHMENT_RETRY_BACKOFF_SECONDS",
    )
    ai_enrichment_max_per_cycle: int = Field(
        default=20,
        ge=1,
        le=1000,
        validation_alias="AI_ENRICHMENT_MAX_PER_CYCLE",
    )
    ai_outbox_enabled: bool = Field(
        default=True,
        validation_alias="AI_OUTBOX_ENABLED",
    )
    ai_outbox_poll_interval_seconds: float = Field(
        default=1,
        ge=0.1,
        validation_alias="AI_OUTBOX_POLL_INTERVAL_SECONDS",
    )
    ai_outbox_batch_size: int = Field(
        default=10,
        ge=1,
        le=1000,
        validation_alias="AI_OUTBOX_BATCH_SIZE",
    )
    ai_outbox_lease_seconds: float = Field(
        default=15,
        ge=1,
        validation_alias="AI_OUTBOX_LEASE_SECONDS",
    )
    ai_outbox_backoff_min_seconds: float = Field(
        default=1,
        ge=0,
        validation_alias="AI_OUTBOX_BACKOFF_MIN_SECONDS",
    )
    ai_outbox_backoff_max_seconds: float = Field(
        default=60,
        ge=0,
        validation_alias="AI_OUTBOX_BACKOFF_MAX_SECONDS",
    )
    ai_outbox_lease_owner: str | None = Field(
        default=None,
        validation_alias="AI_OUTBOX_LEASE_OWNER",
    )
    ai_fraud_model_path: Path | None = Field(
        default=None,
        validation_alias="AI_FRAUD_MODEL_PATH",
    )
    ai_fraud_model_card_path: Path | None = Field(
        default=None,
        validation_alias="AI_FRAUD_MODEL_CARD_PATH",
    )
    ai_fraud_post_auction_enabled: bool = Field(
        default=True,
        validation_alias="AI_FRAUD_POST_AUCTION_ENABLED",
    )
    ai_fraud_post_auction_max_bidders: int = Field(
        default=100,
        ge=1,
        le=10000,
        validation_alias="AI_FRAUD_POST_AUCTION_MAX_BIDDERS",
    )
    ai_fraud_shap_timeout_seconds: float = Field(
        default=5,
        ge=0.1,
        le=60,
        validation_alias="AI_FRAUD_SHAP_TIMEOUT_SECONDS",
    )
    ai_fraud_rule_threshold: float = Field(
        default=2 / 3,
        ge=0,
        le=1,
        validation_alias="AI_FRAUD_RULE_THRESHOLD",
    )
    ai_fraud_rule_weight_tendency: float = Field(
        default=1 / 3,
        ge=0,
        le=1,
        validation_alias="AI_FRAUD_RULE_WEIGHT_TENDENCY",
    )
    ai_fraud_rule_weight_bidding_ratio: float = Field(
        default=1 / 3,
        ge=0,
        le=1,
        validation_alias="AI_FRAUD_RULE_WEIGHT_BIDDING_RATIO",
    )
    ai_fraud_rule_weight_winning_ratio: float = Field(
        default=1 / 3,
        ge=0,
        le=1,
        validation_alias="AI_FRAUD_RULE_WEIGHT_WINNING_RATIO",
    )
    ai_fraud_model_threshold_override: float | None = Field(
        default=None,
        gt=0,
        lt=1,
        validation_alias="AI_FRAUD_MODEL_THRESHOLD_OVERRIDE",
    )

    @field_validator("ai_fraud_model_path", "ai_fraud_model_card_path", mode="before")
    @classmethod
    def empty_path_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("ai_database_url")
    @classmethod
    def database_is_ai_db(cls, value: str) -> str:
        return validate_ai_database_url(value)

    @field_validator("ai_consumer_routing_keys", mode="before")
    @classmethod
    def split_routing_keys(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("ai_consumer_routing_keys")
    @classmethod
    def routing_keys_are_ai_supported(cls, value: list[str]) -> list[str]:
        allowed = {"auction.started", "bid.placed", "auction.ended"}
        unsupported = set(value) - allowed
        if unsupported:
            raise ValueError("unsupported AI consumer routing key")
        return value

    @model_validator(mode="after")
    def outbox_backoff_is_bounded(self) -> "Settings":
        if self.ai_outbox_backoff_max_seconds < self.ai_outbox_backoff_min_seconds:
            raise ValueError("AI_OUTBOX_BACKOFF_MAX_SECONDS must not be below minimum")
        return self

    @model_validator(mode="after")
    def fraud_rule_weights_are_normalized(self) -> "Settings":
        total = (
            self.ai_fraud_rule_weight_tendency
            + self.ai_fraud_rule_weight_bidding_ratio
            + self.ai_fraud_rule_weight_winning_ratio
        )
        if not isclose(total, 1.0, rel_tol=0, abs_tol=1e-9):
            raise ValueError("AI fraud rule weights must sum to 1")
        return self

    @property
    def rabbitmq_connection_url(self) -> str:
        if self.rabbitmq_url:
            return self.rabbitmq_url
        user = quote(self.rabbitmq_user, safe="")
        password = quote(self.rabbitmq_password, safe="")
        return f"amqp://{user}:{password}@{self.rabbitmq_host}:{self.rabbitmq_port}/"

    @property
    def allow_demo_events(self) -> bool:
        if self.ai_environment == "production":
            return False
        if self.ai_consumer_allow_demo is not None:
            return self.ai_consumer_allow_demo
        return True

    @property
    def outbox_lease_owner(self) -> str:
        return self.ai_outbox_lease_owner or f"{gethostname()}-{getpid()}"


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
    "rabbitmq_url": "RABBITMQ_URL",
    "ai_consumer_enabled": "AI_CONSUMER_ENABLED",
    "ai_consumer_queue": "AI_CONSUMER_QUEUE",
    "ai_consumer_exchange": "AI_CONSUMER_EXCHANGE",
    "ai_consumer_routing_keys": "AI_CONSUMER_ROUTING_KEYS",
    "ai_consumer_prefetch": "AI_CONSUMER_PREFETCH",
    "ai_consumer_retry_count": "AI_CONSUMER_RETRY_COUNT",
    "ai_consumer_retry_ttl_ms": "AI_CONSUMER_RETRY_TTL_MS",
    "ai_event_schema_dir": "AI_EVENT_SCHEMA_DIR",
    "auction_service_url": "AUCTION_SERVICE_URL",
    "product_service_url": "PRODUCT_SERVICE_URL",
    "ai_auction_page_size": "AI_AUCTION_PAGE_SIZE",
    "ai_source_timeout_seconds": "AI_SOURCE_TIMEOUT_SECONDS",
    "ai_source_retry_count": "AI_SOURCE_RETRY_COUNT",
    "ai_source_retry_backoff_seconds": "AI_SOURCE_RETRY_BACKOFF_SECONDS",
    "ai_category_cache_ttl_seconds": "AI_CATEGORY_CACHE_TTL_SECONDS",
    "ai_bootstrap_enabled": "AI_BOOTSTRAP_ENABLED",
    "ai_bootstrap_interval_seconds": "AI_BOOTSTRAP_INTERVAL_SECONDS",
    "ai_bootstrap_retry_backoff_seconds": "AI_BOOTSTRAP_RETRY_BACKOFF_SECONDS",
    "ai_enrichment_enabled": "AI_ENRICHMENT_ENABLED",
    "ai_enrichment_interval_seconds": "AI_ENRICHMENT_INTERVAL_SECONDS",
    "ai_enrichment_retry_backoff_seconds": "AI_ENRICHMENT_RETRY_BACKOFF_SECONDS",
    "ai_enrichment_max_per_cycle": "AI_ENRICHMENT_MAX_PER_CYCLE",
    "ai_outbox_enabled": "AI_OUTBOX_ENABLED",
    "ai_outbox_poll_interval_seconds": "AI_OUTBOX_POLL_INTERVAL_SECONDS",
    "ai_outbox_batch_size": "AI_OUTBOX_BATCH_SIZE",
    "ai_outbox_lease_seconds": "AI_OUTBOX_LEASE_SECONDS",
    "ai_outbox_backoff_min_seconds": "AI_OUTBOX_BACKOFF_MIN_SECONDS",
    "ai_outbox_backoff_max_seconds": "AI_OUTBOX_BACKOFF_MAX_SECONDS",
    "ai_outbox_lease_owner": "AI_OUTBOX_LEASE_OWNER",
    "ai_fraud_model_path": "AI_FRAUD_MODEL_PATH",
    "ai_fraud_model_card_path": "AI_FRAUD_MODEL_CARD_PATH",
    "ai_fraud_post_auction_enabled": "AI_FRAUD_POST_AUCTION_ENABLED",
    "ai_fraud_post_auction_max_bidders": "AI_FRAUD_POST_AUCTION_MAX_BIDDERS",
    "ai_fraud_shap_timeout_seconds": "AI_FRAUD_SHAP_TIMEOUT_SECONDS",
    "ai_fraud_rule_threshold": "AI_FRAUD_RULE_THRESHOLD",
    "ai_fraud_rule_weight_tendency": "AI_FRAUD_RULE_WEIGHT_TENDENCY",
    "ai_fraud_rule_weight_bidding_ratio": "AI_FRAUD_RULE_WEIGHT_BIDDING_RATIO",
    "ai_fraud_rule_weight_winning_ratio": "AI_FRAUD_RULE_WEIGHT_WINNING_RATIO",
    "ai_fraud_model_threshold_override": "AI_FRAUD_MODEL_THRESHOLD_OVERRIDE",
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
    if not settings.ai_event_schema_dir.is_dir():
        raise RuntimeError(
            "Invalid AI service configuration: AI_EVENT_SCHEMA_DIR must point "
            "to a readable event schema directory"
        ) from None
    return settings

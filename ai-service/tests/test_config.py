from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, get_database_url, get_settings


def test_missing_required_environment_is_reported_without_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "AI_DATABASE_URL",
        "JWT_PUBLIC_KEY_PATH",
        "JWT_ISSUER",
        "JWT_AUDIENCE",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()

    with pytest.raises(RuntimeError, match="AI_DATABASE_URL") as error:
        get_settings(env_file=None)

    assert "JWT_PUBLIC_KEY_PATH" in str(error.value)
    assert "online-auction" not in str(error.value)
    get_settings.cache_clear()


def test_database_url_cannot_target_another_service_database(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    key_path = tmp_path / "public.pem"
    key_path.write_text("test public key", encoding="utf-8")
    monkeypatch.setenv("AI_DATABASE_URL", "postgresql://ai_app:test@localhost:5432/auth_db")
    monkeypatch.setenv("JWT_PUBLIC_KEY_PATH", str(key_path))
    monkeypatch.setenv("JWT_ISSUER", "online-auction")
    monkeypatch.setenv("JWT_AUDIENCE", "online-auction-api")
    get_settings.cache_clear()

    with pytest.raises(RuntimeError, match="AI_DATABASE_URL"):
        get_settings(env_file=None)
    get_settings.cache_clear()


def test_invalid_database_url_errors_do_not_echo_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AI_DATABASE_URL",
        "postgresql://ai_app:do-not-print-this@localhost:5432/auth_db",
    )

    with pytest.raises(RuntimeError, match="AI_DATABASE_URL") as error:
        get_database_url(env_file=None)

    assert "do-not-print-this" not in str(error.value)


def test_consumer_routing_keys_parse_comma_separated_values(
    settings: Settings,
) -> None:
    configured = Settings(
        ai_database_url=settings.ai_database_url,
        jwt_public_key_path=settings.jwt_public_key_path,
        jwt_issuer=settings.jwt_issuer,
        jwt_audience=settings.jwt_audience,
        ai_environment="test",
        ai_consumer_routing_keys="auction.started,bid.placed",
    )

    assert configured.ai_consumer_routing_keys == [
        "auction.started",
        "bid.placed",
    ]


def test_consumer_routing_keys_reject_payment_event(settings: Settings) -> None:
    with pytest.raises(ValidationError):
        Settings(
            ai_database_url=settings.ai_database_url,
            jwt_public_key_path=settings.jwt_public_key_path,
            jwt_issuer=settings.jwt_issuer,
            jwt_audience=settings.jwt_audience,
            ai_environment="test",
            ai_consumer_routing_keys="payment.succeeded",
        )


def test_consumer_demo_default_follows_environment(settings: Settings) -> None:
    assert settings.allow_demo_events is True
    assert (
        settings.model_copy(
            update={
                "ai_environment": "production",
                "ai_consumer_allow_demo": True,
            }
        ).allow_demo_events
        is False
    )


def test_rabbitmq_url_uses_platform_user_and_password(settings: Settings) -> None:
    configured = settings.model_copy(
        update={
            "rabbitmq_url": None,
            "rabbitmq_user": "auction",
            "rabbitmq_password": "p@ss",
            "rabbitmq_host": "broker",
            "rabbitmq_port": 5673,
        },
    )

    assert configured.rabbitmq_connection_url == ("amqp://auction:p%40ss@broker:5673/")


def test_outbox_lease_owner_defaults_to_host_and_pid(settings: Settings) -> None:
    assert settings.outbox_lease_owner
    assert "-" in settings.outbox_lease_owner


def test_outbox_backoff_max_must_not_be_below_min(settings: Settings) -> None:
    with pytest.raises(ValidationError):
        Settings(
            ai_database_url=settings.ai_database_url,
            jwt_public_key_path=settings.jwt_public_key_path,
            jwt_issuer=settings.jwt_issuer,
            jwt_audience=settings.jwt_audience,
            ai_environment="test",
            ai_outbox_backoff_min_seconds=10,
            ai_outbox_backoff_max_seconds=5,
        )

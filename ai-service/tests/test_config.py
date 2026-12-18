from pathlib import Path

import pytest

from app.config import get_database_url, get_settings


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

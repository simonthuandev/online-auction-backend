from pathlib import Path

from sqlalchemy import create_engine

from app.config import Settings
from app.db import check_readiness
from app.migrate import upgrade


def _sqlite_settings(database_path: Path) -> Settings:
    return Settings.model_construct(
        ai_database_url=f"sqlite:///{database_path.as_posix()}",
        db_connect_timeout_seconds=1,
    )


def test_readiness_requires_database_migrations_to_be_applied(tmp_path: Path) -> None:
    database_path = tmp_path / "not-yet-migrated.sqlite"
    settings = _sqlite_settings(database_path)

    assert not check_readiness(settings, "request-before-migrate")
    upgrade(settings.ai_database_url)
    assert check_readiness(settings, "request-after-migrate")


def test_readiness_is_false_when_database_cannot_be_reached(tmp_path: Path) -> None:
    settings = Settings.model_construct(
        ai_database_url="postgresql+psycopg://ai_app:test@127.0.0.1:1/ai_db",
        db_connect_timeout_seconds=1,
    )

    assert not check_readiness(settings, "request-database-down")


def test_readiness_checks_revision_heads_not_only_version_table(tmp_path: Path) -> None:
    database_path = tmp_path / "outdated.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                'CREATE TABLE "alembic_version" (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'
            )
            connection.exec_driver_sql(
                "INSERT INTO \"alembic_version\" (version_num) VALUES ('0000_old')"
            )
    finally:
        engine.dispose()

    assert not check_readiness(_sqlite_settings(database_path), "request-old-migration")

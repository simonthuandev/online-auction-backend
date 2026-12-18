import os
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from app.config import Settings, validate_ai_database_url
from app.db import check_readiness
from app.migrate import create_alembic_config, upgrade

pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    not os.environ.get("AI_TEST_DATABASE_URL"),
    reason="set AI_TEST_DATABASE_URL to the dedicated ai_db database",
)
def test_real_ai_db_migrations_are_repeatable_and_ready() -> None:
    database_url = validate_ai_database_url(os.environ["AI_TEST_DATABASE_URL"])
    upgrade(database_url)
    upgrade(database_url)

    config = create_alembic_config(database_url)
    expected_heads = set(ScriptDirectory.from_config(config).get_heads())
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            applied_heads = set(MigrationContext.configure(connection).get_current_heads())
    finally:
        engine.dispose()

    settings = Settings.model_construct(
        ai_database_url=database_url,
        db_connect_timeout_seconds=2,
        jwt_public_key_path=Path("unused"),
        jwt_issuer="online-auction",
        jwt_audience="online-auction-api",
    )
    assert applied_heads == expected_heads
    assert check_readiness(settings, "integration-ready-check")

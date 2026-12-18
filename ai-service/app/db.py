import logging

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings, sqlalchemy_database_url
from app.migrate import create_alembic_config

logger = logging.getLogger("ai_service")


def check_readiness(settings: Settings, request_id: str) -> bool:
    url = sqlalchemy_database_url(settings.ai_database_url)
    connect_args = (
        {"connect_timeout": settings.db_connect_timeout_seconds}
        if url.startswith("postgresql")
        else {}
    )
    engine: Engine | None = None
    try:
        engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            applied = set(MigrationContext.configure(connection).get_current_heads())
            expected = set(
                ScriptDirectory.from_config(
                    create_alembic_config(settings.ai_database_url)
                ).get_heads()
            )
        return applied == expected
    except (SQLAlchemyError, CommandError, OSError) as error:
        logger.warning(
            "database readiness check failed",
            extra={"request_id": request_id, "reason_type": type(error).__name__},
        )
        return False
    finally:
        if engine is not None:
            engine.dispose()

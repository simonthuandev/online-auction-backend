import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

from app.config import get_database_url, sqlalchemy_database_url

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def create_alembic_config(
    database_url: str,
    config_path: Path = ALEMBIC_INI,
) -> Config:
    config = Config(str(config_path))
    sqlalchemy_url = sqlalchemy_database_url(database_url)
    config.set_main_option("sqlalchemy.url", sqlalchemy_url.replace("%", "%%"))
    return config


def upgrade(database_url: str | None = None, config_path: Path = ALEMBIC_INI) -> None:
    if database_url is None:
        database_url = get_database_url()
    command.upgrade(create_alembic_config(database_url, config_path), "head")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] != "upgrade":
        raise SystemExit("Usage: python -m app.migrate upgrade")
    upgrade()


if __name__ == "__main__":
    main()

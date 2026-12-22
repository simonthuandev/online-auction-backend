import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from app.migrate import ALEMBIC_INI, create_alembic_config, upgrade

LATEST_REVISION = "0010_merge_ai_heads"


def _copy_migrations(destination: Path) -> Path:
    source = ALEMBIC_INI.parent / "app" / "migrations"
    copied = destination / "migrations"
    shutil.copytree(source, copied)
    config_path = destination / "alembic.ini"
    config_path.write_text(
        f"[alembic]\nscript_location = {copied.as_posix()}\nsqlalchemy.url = sqlite:///unused.db\n",
        encoding="utf-8",
    )
    return config_path


def test_upgrade_is_idempotent_and_creates_ai_tables(tmp_path: Path) -> None:
    database_path = tmp_path / "ai_db.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    upgrade(database_url)
    upgrade(database_url)

    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(text('SELECT version_num FROM "alembic_version"')).all()
        assert rows == [(LATEST_REVISION,)]
        assert inspect(engine).get_table_names() == [
            "AuctionProjection",
            "BidProjection",
            "FraudCase",
            "FraudScore",
            "Interaction",
            "InteractionRequest",
            "OutboxEvent",
            "ProcessedEvent",
            "ProductVector",
            "RecommendationLog",
            "UserProfile",
            "alembic_version",
        ]
        columns = {
            column["name"]: column for column in inspect(engine).get_columns("ProcessedEvent")
        }
        assert set(columns) == {"consumerName", "eventId", "processedAt"}
        assert columns["processedAt"]["nullable"] is False
        auction_columns = {
            column["name"]: column for column in inspect(engine).get_columns("AuctionProjection")
        }
        assert "lastAggregateVersion" in auction_columns
        assert "needsEnrichment" in auction_columns
        bid_columns = {
            column["name"]: column for column in inspect(engine).get_columns("BidProjection")
        }
        assert {"bidId", "auctionId", "bidderId", "amount"} <= set(bid_columns)
        outbox_columns = {
            column["name"]: column for column in inspect(engine).get_columns("OutboxEvent")
        }
        assert {
            "id",
            "aggregateId",
            "aggregateVersion",
            "exchange",
            "routingKey",
            "envelope",
            "status",
            "attempts",
            "availableAt",
            "leaseUntil",
            "leaseOwner",
            "lastError",
            "createdAt",
            "sentAt",
        } <= set(outbox_columns)
        fraud_columns = {
            column["name"]: column for column in inspect(engine).get_columns("FraudScore")
        }
        assert {
            "id",
            "sourceEventId",
            "auctionId",
            "bidderId",
            "stage",
            "score",
            "flagged",
            "reasons",
            "features",
            "modelVersion",
            "threshold",
            "mode",
            "scoredAt",
            "createdAt",
        } == set(fraud_columns)
        fraud_uniques = inspect(engine).get_unique_constraints("FraudScore")
        assert any(
            set(uc["column_names"]) == {"sourceEventId", "bidderId", "stage"}
            for uc in fraud_uniques
        )
        fraud_indexes = {idx["name"]: idx for idx in inspect(engine).get_indexes("FraudScore")}
        assert "FraudScore_realtime_event_uq" in fraud_indexes
        assert fraud_indexes["FraudScore_realtime_event_uq"]["unique"]
        assert fraud_indexes["FraudScore_realtime_event_uq"]["column_names"] == ["sourceEventId"]
        fraud_case_columns = {
            column["name"]: column for column in inspect(engine).get_columns("FraudCase")
        }
        assert {
            "id",
            "fraudScoreId",
            "auctionId",
            "bidderId",
            "status",
            "score",
            "reasons",
            "modelVersion",
            "flaggedAt",
            "reviewedBy",
            "reviewedAt",
            "note",
            "createdAt",
            "updatedAt",
        } == set(fraud_case_columns)
        assert {column["name"] for column in inspect(engine).get_columns("RecommendationLog")} == {
            "id",
            "requestId",
            "userId",
            "kind",
            "sourceAuctionId",
            "requestedLimit",
            "source",
            "items",
            "createdAt",
        }
        fraud_case_checks = {
            check["name"] for check in inspect(engine).get_check_constraints("FraudCase")
        }
        assert {
            "FraudCase_status_check",
            "FraudCase_score_check",
            "FraudCase_review_consistency_check",
            "FraudCase_note_length_check",
        } <= fraud_case_checks
        fraud_case_indexes = {
            index["name"]: index for index in inspect(engine).get_indexes("FraudCase")
        }
        assert "FraudCase_created_id_idx" in fraud_case_indexes
        assert "FraudCase_status_created_id_idx" in fraud_case_indexes
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "previous_head",
    [
        "0005_outbox_event",
        "0006_fraud_score",
        "0009_fraud_case_review",
        "0009_recommendation_log",
    ],
)
def test_upgrade_from_either_branch_preserves_data(tmp_path: Path, previous_head: str) -> None:
    database_url = f"sqlite:///{(tmp_path / 'existing.sqlite').as_posix()}"
    command.upgrade(create_alembic_config(database_url), previous_head)
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    'INSERT INTO "ProductVector" ("productId", "modelVersion", weights) '
                    "VALUES ('00000000000040008000000000000001', "
                    "'00000000000040008000000000000002', '{}')"
                )
            )
            if previous_head == "0009_recommendation_log":
                connection.execute(
                    text(
                        'INSERT INTO "RecommendationLog" '
                        '("id","requestId","userId","kind","requestedLimit",'
                        '"source","items","createdAt") '
                        "VALUES ('00000000000040008000000000000003', "
                        "'00000000000040008000000000000004', "
                        "'00000000000040008000000000000005', "
                        "'for_me', 10, 'cold_start', '[]', '2026-01-01 00:00:00')"
                    )
                )
            elif previous_head == "0009_fraud_case_review":
                connection.execute(
                    text(
                        'INSERT INTO "FraudCase" '
                        '("id","auctionId","bidderId","status","score",'
                        '"reasons","modelVersion","flaggedAt") '
                        "VALUES ('00000000000040008000000000000003', "
                        "'00000000000040008000000000000004', "
                        "'00000000000040008000000000000005', "
                        "'PENDING', 0.9, '[]', 'rules-v1', '2026-01-01 00:00:00')"
                    )
                )
        upgrade(database_url)
        upgrade(database_url)
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == (LATEST_REVISION,)
            assert connection.scalar(text('SELECT COUNT(*) FROM "ProductVector"')) == 1
            if previous_head == "0009_recommendation_log":
                assert connection.scalar(text('SELECT COUNT(*) FROM "RecommendationLog"')) == 1
            elif previous_head == "0009_fraud_case_review":
                assert connection.scalar(text('SELECT COUNT(*) FROM "FraudCase"')) == 1
        assert {
            "OutboxEvent",
            "Interaction",
            "InteractionRequest",
            "FraudScore",
            "FraudCase",
            "RecommendationLog",
            "UserProfile",
        } <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_failed_revision_is_not_recorded_or_partially_applied(tmp_path: Path) -> None:
    migrations_path = tmp_path / "migrations"
    config_path = _copy_migrations(tmp_path)
    failing = migrations_path / "versions" / "0011_failing.py"
    failing.write_text(
        "from alembic import op\n"
        "revision = '0011_failing'\n"
        f"down_revision = '{LATEST_REVISION}'\n"
        "branch_labels = None\n"
        "depends_on = None\n"
        "def upgrade():\n"
        "    op.execute('CREATE TABLE rollback_probe (id INTEGER PRIMARY KEY)')\n"
        "    raise RuntimeError('deliberate migration failure')\n"
        "def downgrade():\n"
        "    pass\n",
        encoding="utf-8",
    )
    database_path = tmp_path / "failed.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"

    try:
        upgrade(database_url, config_path)
    except RuntimeError as error:
        assert "deliberate migration failure" in str(error)
    else:
        raise AssertionError("failed revision unexpectedly succeeded")

    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        assert "rollback_probe" not in inspector.get_table_names()
        with engine.connect() as connection:
            rows = connection.execute(text('SELECT version_num FROM "alembic_version"')).all()
        assert rows == [(LATEST_REVISION,)]
    finally:
        engine.dispose()

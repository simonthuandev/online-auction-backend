"""Opt-in PostgreSQL F18 fraud review integration checks."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import sqlalchemy_database_url, validate_ai_database_url
from app.fraud.models import FraudCase, FraudScore
from app.fraud.routes import FraudCaseRepository
from app.migrate import upgrade

pytestmark = pytest.mark.integration

DATABASE_URL = os.environ.get("AI_TEST_DATABASE_URL")


def _score(*, score_id: UUID, auction_id: UUID, bidder_id: UUID, now: datetime) -> FraudScore:
    return FraudScore(
        id=score_id,
        source_event_id=uuid4(),
        auction_id=auction_id,
        bidder_id=bidder_id,
        stage="post_auction",
        score=0.75,
        flagged=True,
        reasons=["high_bidding_ratio"],
        features={"successive_outbidding": None},
        model_version="rules-v1",
        threshold=2 / 3,
        mode="rules",
        scored_at=now,
        created_at=now,
    )


def _case(
    *,
    case_id: UUID,
    score_id: UUID,
    auction_id: UUID,
    bidder_id: UUID,
    now: datetime,
    status: str = "PENDING",
) -> FraudCase:
    return FraudCase(
        id=case_id,
        fraud_score_id=score_id,
        auction_id=auction_id,
        bidder_id=bidder_id,
        status=status,
        score=0.75,
        reasons=["high_bidding_ratio"],
        model_version="rules-v1",
        flagged_at=now,
        reviewed_by=None,
        reviewed_at=None,
        note=None,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_postgres_review_concurrency_pagination_stats_and_side_effects() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        assert DATABASE_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        repository = FraudCaseRepository(session_factory)
        now = datetime(2026, 10, 25, 10, 0, tzinfo=UTC)
        ids = [UUID(int=index) for index in range(1, 5)]
        score_ids = [uuid4() for _ in ids]
        invalid_case_id = uuid4()
        invalid_score_id = uuid4()
        auction_ids = [uuid4() for _ in ids]
        bidder_ids = [uuid4() for _ in ids]
        reviewer_a = uuid4()
        reviewer_b = uuid4()

        try:
            baseline_stats = await repository.stats()
            async with session_factory() as session, session.begin():
                session.add_all(
                    [
                        _score(
                            score_id=score_ids[index],
                            auction_id=auction_ids[index],
                            bidder_id=bidder_ids[index],
                            now=now,
                        )
                        for index in range(len(ids))
                    ]
                )
                await session.flush()
                session.add_all(
                    [
                        _case(
                            case_id=ids[index],
                            score_id=score_ids[index],
                            auction_id=auction_ids[index],
                            bidder_id=bidder_ids[index],
                            now=now,
                        )
                        for index in range(len(ids))
                    ]
                )

            before = datetime.now(UTC)
            results = await asyncio.gather(
                repository.review_case(
                    case_id=ids[3],
                    status="CONFIRMED",
                    note="Reviewed",
                    reviewed_by=reviewer_a,
                ),
                repository.review_case(
                    case_id=ids[3],
                    status="DISMISSED",
                    note="Reviewed",
                    reviewed_by=reviewer_b,
                ),
            )
            after = datetime.now(UTC)

            assert sorted(result.outcome for result in results) == ["conflict", "updated"]
            updated = next(result for result in results if result.outcome == "updated")
            assert updated.detail is not None
            assert updated.detail.case.reviewed_by in (reviewer_a, reviewer_b)
            assert updated.detail.case.reviewed_at is not None
            assert before <= updated.detail.case.reviewed_at <= after

            winner = updated.detail.case.reviewed_by
            assert winner is not None
            same = await repository.review_case(
                case_id=ids[3],
                status=updated.detail.case.status,
                note="Reviewed",
                reviewed_by=winner,
            )
            assert same.outcome == "idempotent"

            pending, total = await repository.list_cases(
                page=1,
                page_size=2,
                status="PENDING",
            )
            assert total == 3
            assert [case.id for case in pending] == [ids[2], ids[1]]
            second_page, _ = await repository.list_cases(
                page=2,
                page_size=2,
                status="PENDING",
            )
            assert [case.id for case in second_page] == [ids[0]]

            assert await repository.stats() == {
                "pending": baseline_stats["pending"] + 3,
                "confirmed": baseline_stats["confirmed"]
                + int(updated.detail.case.status == "CONFIRMED"),
                "dismissed": baseline_stats["dismissed"]
                + int(updated.detail.case.status == "DISMISSED"),
            }

            async with session_factory() as session:
                outbox_count = await session.scalar(
                    text('SELECT COUNT(*) FROM "OutboxEvent" WHERE "aggregateId" = :case_id'),
                    {"case_id": str(ids[3])},
                )
                assert outbox_count == 0

            invalid_score = _score(
                score_id=invalid_score_id,
                auction_id=uuid4(),
                bidder_id=uuid4(),
                now=now,
            )
            async with session_factory() as session, session.begin():
                session.add(invalid_score)
            invalid_case = _case(
                case_id=invalid_case_id,
                score_id=invalid_score_id,
                auction_id=invalid_score.auction_id,
                bidder_id=invalid_score.bidder_id,
                now=now,
                status="CONFIRMED",
            )
            try:
                async with session_factory() as session, session.begin():
                    session.add(invalid_case)
                    await session.flush()
            except IntegrityError:
                pass
            else:
                raise AssertionError("review consistency check unexpectedly accepted invalid case")
        finally:
            async with session_factory() as session, session.begin():
                await session.execute(
                    delete(FraudCase).where(FraudCase.id.in_([*ids, invalid_case_id]))
                )
                await session.execute(
                    delete(FraudScore).where(FraudScore.id.in_([*score_ids, invalid_score_id]))
                )
            await engine.dispose()

    asyncio.run(scenario())

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.migrate import upgrade
from app.projections.models import AuctionProjection
from app.projections.rest_client import SourceRestError
from app.projections.vectors import ProductVectorSyncWorker


class _AsyncSessionAdapter:
    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> Any:
        return self._sync.execute(stmt, *args, **kwargs)

    async def run_sync(self, fn: Any) -> Any:
        return fn(self._sync)


class _AsyncContext:
    def __init__(self, session_factory: sessionmaker[Session], *, transactional: bool) -> None:
        self._factory = session_factory
        self._transactional = transactional
        self._session: Session | None = None

    async def __aenter__(self) -> _AsyncSessionAdapter:
        self._session = self._factory()
        return _AsyncSessionAdapter(self._session)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        assert self._session is not None
        if self._transactional:
            if exc_type is None:
                self._session.commit()
            else:
                self._session.rollback()
        self._session.close()


class _FakeSessionFactory:
    def __init__(self, sync_factory: sessionmaker[Session]) -> None:
        self._sync_factory = sync_factory

    def __call__(self) -> _AsyncContext:
        return _AsyncContext(self._sync_factory, transactional=False)


class _TransactionalSessionAdapter(_AsyncSessionAdapter):
    def begin(self) -> _BeginContext:
        return _BeginContext(self._sync)


class _BeginContext:
    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    async def __aenter__(self) -> _BeginContext:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is None:
            self._sync.commit()
        else:
            self._sync.rollback()


class _TransactionalSessionFactory:
    def __init__(self, sync_factory: sessionmaker[Session]) -> None:
        self._sync_factory = sync_factory

    def __call__(self) -> _TransactionalContext:
        return _TransactionalContext(self._sync_factory)


class _TransactionalContext:
    def __init__(self, sync_factory: sessionmaker[Session]) -> None:
        self._sync_factory = sync_factory
        self._session: Session | None = None

    async def __aenter__(self) -> _TransactionalSessionAdapter:
        self._session = self._sync_factory()
        return _TransactionalSessionAdapter(self._session)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        assert self._session is not None
        self._session.close()


class _FakeProductClient:
    def __init__(self, payloads: dict[UUID, dict[str, Any] | Exception]) -> None:
        self._payloads = payloads
        self.calls: list[UUID] = []

    async def get_product(self, product_id: UUID, *, correlation_id: UUID) -> dict[str, Any]:
        del correlation_id
        self.calls.append(product_id)
        item = self._payloads[product_id]
        if isinstance(item, Exception):
            raise item
        return item


def test_product_vector_sync_populates_caches_and_tolerates_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "vector_sync.sqlite"
    db_url = f"sqlite+pysqlite:///{db_path}"
    upgrade(db_url)

    engine = create_engine(db_url, future=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    p1 = uuid4()
    p2 = uuid4()
    p_fail = uuid4()
    cat1 = uuid4()
    now = datetime.now(UTC)

    with factory() as s, s.begin():
        for pid in (p1, p2, p_fail):
            s.add(
                AuctionProjection(
                    auction_id=uuid4(),
                    product_id=pid,
                    seller_id=uuid4(),
                    category_id=cat1,
                    status="ACTIVE",
                    start_time=now - timedelta(hours=1),
                    end_time=now + timedelta(hours=2),
                    last_aggregate_version=1,
                    needs_enrichment=False,
                    created_at=now,
                    updated_at=now,
                )
            )

    client = _FakeProductClient(
        {
            p1: {
                "title": "Đồng hồ Omega cổ điển",
                "description": "Máy cơ tự động Thụy Sĩ",
                "categoryId": str(cat1),
                "category": {"id": str(cat1), "name": "Đồng hồ"},
                "condition": "USED",
            },
            p2: {
                "title": "Máy ảnh Leica M3",
                "description": "Ống kính 50mm nguyên bản",
                "category": {"id": str(cat1), "name": "Máy ảnh"},
                "condition": "LIKE_NEW",
            },
            p_fail: SourceRestError("temporary outage"),
        }
    )

    worker = ProductVectorSyncWorker(
        _TransactionalSessionFactory(factory),  # type: ignore[arg-type]
        client,  # type: ignore[arg-type]
    )

    # First run fetches all 3, tolerates p_fail, persists 2 vectors
    synced_1 = asyncio.run(worker.run_once())
    assert synced_1 == 2
    assert len(client.calls) == 3

    with factory() as s:
        stored_ids = {
            UUID(str(row[0]))
            for row in s.execute(text('SELECT "productId" FROM "ProductVector"')).all()
        }
    assert stored_ids == {p1, p2}

    # Add a third good product (fix p_fail) -> cached p1, p2 must not be re-fetched!
    client._payloads[p_fail] = {
        "title": "Bình gốm cổ Chu Đậu",
        "description": "Gốm men lam thế kỷ 15",
        "categoryId": str(cat1),
        "condition": "GOOD",
    }
    client.calls.clear()
    synced_2 = asyncio.run(worker.run_once())
    assert synced_2 == 3
    assert client.calls == [p_fail]

    # Third run: all auction products already have vectors -> 0 HTTP calls!
    client.calls.clear()
    synced_3 = asyncio.run(worker.run_once())
    assert synced_3 == 0
    assert client.calls == []

    engine.dispose()

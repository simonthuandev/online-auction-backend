import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.projections.repository import ProjectionRepository, normalize_uuid
from app.projections.rest_client import AuctionRestClient, SourceRestError

logger = logging.getLogger("ai_service")


class BootstrapRunner:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        client: AuctionRestClient,
        *,
        page_size: int,
        repository: ProjectionRepository | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._page_size = page_size
        self._repository = repository or ProjectionRepository()

    async def run_once(self) -> int:
        count = 0
        open_auction_ids: list[UUID] = []
        for status, sort in (
            ("PENDING", "starting_soon"),
            ("ACTIVE", "ending_soon"),
        ):
            loaded_count, auction_ids = await self._load_status(status, sort)
            count += loaded_count
            open_auction_ids.extend(auction_ids)
        for auction_id in open_auction_ids:
            count += await self.load_bids_for_auction(auction_id)
        return count

    async def _load_status(
        self,
        status: str,
        sort: str,
    ) -> tuple[int, list[UUID]]:
        count = 0
        auction_ids: list[UUID] = []
        page = 1
        correlation_id = uuid4()
        while True:
            response = await self._client.list_auctions(
                status=status,
                sort=sort,
                page=page,
                page_size=self._page_size,
                correlation_id=correlation_id,
            )
            items = self._validate_items(response)
            total = response.get("total")
            if not isinstance(total, int) or isinstance(total, bool) or total < 0:
                raise SourceRestError("auction page total is invalid")

            async with self._session_factory() as session:
                async with session.begin():
                    for item in items:
                        await self._repository.upsert_rest_snapshot(session, item)
                        auction_ids.append(normalize_uuid(item.get("id")))
            count += len(items)

            if not items or page * self._page_size >= total:
                break
            page += 1
        return count, auction_ids

    @staticmethod
    def _validate_items(response: dict[str, Any]) -> list[dict[str, Any]]:
        items = response.get("items")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise SourceRestError("auction page items are invalid")
        return items

    async def load_bids_for_auction(self, auction_id: UUID) -> int:
        count = 0
        page = 1
        correlation_id = uuid4()
        while True:
            response = await self._client.list_bids(
                auction_id=auction_id,
                page=page,
                page_size=self._page_size,
                correlation_id=correlation_id,
            )
            items = self._validate_items(response)
            total = response.get("total")
            if not isinstance(total, int) or isinstance(total, bool) or total < 0:
                raise SourceRestError("bid page total is invalid")
            async with self._session_factory() as session:
                async with session.begin():
                    for item in items:
                        await self._repository.insert_rest_bid(session, item)
            count += len(items)
            if not items or page * self._page_size >= total:
                break
            page += 1
        return count

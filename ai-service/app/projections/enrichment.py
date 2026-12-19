import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.projections.models import AuctionProjection
from app.projections.repository import ProjectionRepository
from app.projections.rest_client import ProductRestClient, SourceRestError

logger = logging.getLogger("ai_service")


class ProductCategoryCache:
    def __init__(self, ttl_seconds: float) -> None:
        self._ttl = timedelta(seconds=ttl_seconds)
        self._values: dict[UUID, tuple[datetime, UUID]] = {}

    def get(self, product_id: UUID) -> UUID | None:
        entry = self._values.get(product_id)
        if entry is None:
            return None
        expires_at, category_id = entry
        if expires_at <= datetime.now(UTC):
            self._values.pop(product_id, None)
            return None
        return category_id

    def set(self, product_id: UUID, category_id: UUID) -> None:
        self._values[product_id] = (
            datetime.now(UTC) + self._ttl,
            category_id,
        )


class EnrichmentWorker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        client: ProductRestClient,
        *,
        cache_ttl_seconds: float,
        max_per_cycle: int,
        repository: ProjectionRepository | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._cache = ProductCategoryCache(cache_ttl_seconds)
        self._max_per_cycle = max_per_cycle
        self._repository = repository or ProjectionRepository()

    async def run_once(self) -> int:
        async with self._session_factory() as session:
            candidates = await self._repository.list_needs_enrichment(
                session,
                self._max_per_cycle,
            )

        enriched = 0
        for auction_id, product_id in candidates:
            category_id = self._cache.get(product_id)
            if category_id is None:
                try:
                    category_id = await self._client.get_category(
                        product_id,
                        correlation_id=auction_id,
                    )
                except SourceRestError as error:
                    logger.warning(
                        "category_enrichment_failed",
                        extra={
                            "auction_id": str(auction_id),
                            "product_id": str(product_id),
                            "reason_type": type(error).__name__,
                        },
                    )
                    continue
                self._cache.set(product_id, category_id)

            async with self._session_factory() as session:
                async with session.begin():
                    projection = await session.get(AuctionProjection, auction_id)
                    if projection is None:
                        continue
                    projection.category_id = category_id
                    projection.needs_enrichment = False
                    projection.enriched_at = datetime.now(UTC)
                    projection.updated_at = datetime.now(UTC)
            enriched += 1
        return enriched

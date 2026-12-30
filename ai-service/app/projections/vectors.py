"""Background sync worker that keeps ai_db ProductVector populated for live recommendations."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.projections.models import AuctionProjection
from app.projections.rest_client import ProductRestClient, SourceRestError
from app.recommend.content import ProductContent, build_product_vectors
from app.recommend.product_vectors import replace_product_vectors

logger = logging.getLogger("ai_service")


def _parse_optional_uuid(value: object) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _parse_optional_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _product_content_from_payload(product_id: UUID, payload: dict[str, Any]) -> ProductContent:
    category = payload.get("category")
    category_dict = category if isinstance(category, dict) else None
    category_name = _parse_optional_str(category_dict.get("name")) if category_dict else None
    raw_category_id = payload.get("categoryId")
    if raw_category_id is None and category_dict is not None:
        raw_category_id = category_dict.get("id")
    return ProductContent(
        product_id=product_id,
        title=_parse_optional_str(payload.get("title")),
        description=_parse_optional_str(payload.get("description")),
        category_name=category_name,
        category_id=_parse_optional_uuid(raw_category_id),
        condition=_parse_optional_str(payload.get("condition")),
    )


class ProductVectorSyncWorker:
    """Rebuilds the TF-IDF ProductVector snapshot whenever new auction products appear."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        client: ProductRestClient,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._content_cache: dict[UUID, ProductContent] = {}

    async def run_once(self) -> int:
        async with self._session_factory() as session:
            auction_rows = await session.execute(select(AuctionProjection.product_id).distinct())
            vector_rows = await session.execute(text('SELECT "productId" FROM "ProductVector"'))
            auction_product_ids = {
                parsed
                for row in auction_rows.scalars().all()
                if (parsed := _parse_optional_uuid(row)) is not None
            }
            existing_vector_ids = {
                parsed
                for row in vector_rows.scalars().all()
                if (parsed := _parse_optional_uuid(row)) is not None
            }

        if not auction_product_ids or auction_product_ids.issubset(existing_vector_ids):
            return 0

        contents: list[ProductContent] = []
        for product_id in sorted(auction_product_ids):
            cached = self._content_cache.get(product_id)
            if cached is not None:
                contents.append(cached)
                continue
            try:
                payload = await self._client.get_product(
                    product_id,
                    correlation_id=uuid4(),
                )
            except SourceRestError as error:
                logger.warning(
                    "product_vector_fetch_failed",
                    extra={
                        "product_id": str(product_id),
                        "reason_type": type(error).__name__,
                    },
                )
                continue
            content = _product_content_from_payload(product_id, payload)
            self._content_cache[product_id] = content
            contents.append(content)

        if not contents:
            return 0

        vectors = build_product_vectors(contents)
        async with self._session_factory() as session:
            async with session.begin():
                await session.run_sync(
                    lambda sync_session: replace_product_vectors(
                        sync_session.connection(),
                        vectors,
                    )
                )
        return len(vectors)

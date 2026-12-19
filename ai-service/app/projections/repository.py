from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.messaging.envelope import IntegrationEvent
from app.messaging.errors import PermanentMessageError
from app.projections.models import AuctionProjection, BidProjection

AUCTION_STATUSES = {
    "INITIALIZING",
    "PENDING",
    "ACTIVE",
    "ENDED",
    "CANCELLED",
}


def normalize_uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise PermanentMessageError("INVALID_UUID")
    try:
        return UUID(value)
    except (ValueError, AttributeError) as error:
        raise PermanentMessageError("INVALID_UUID") from error


def should_apply(existing_version: int, incoming_version: int) -> bool:
    return incoming_version > existing_version


def parse_datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise PermanentMessageError("INVALID_DATETIME")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise PermanentMessageError("INVALID_DATETIME") from error
    if parsed.tzinfo is None:
        raise PermanentMessageError("INVALID_DATETIME")
    return parsed.astimezone(UTC)


def parse_money(value: object) -> Decimal:
    if not isinstance(value, str):
        raise PermanentMessageError("INVALID_MONEY")
    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError) as error:
        raise PermanentMessageError("INVALID_MONEY") from error
    if not amount.is_finite() or amount < 0:
        raise PermanentMessageError("INVALID_MONEY")
    return amount


def _payload_value(event: IntegrationEvent, name: str) -> Any:
    value = event.payload.get(name)
    if value is None:
        raise PermanentMessageError("MISSING_EVENT_FIELD")
    return value


class ProjectionRepository:
    async def apply_event(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
    ) -> None:
        aggregate_id = normalize_uuid(event.aggregate_id)
        auction_id = normalize_uuid(_payload_value(event, "auctionId"))
        if aggregate_id != auction_id:
            raise PermanentMessageError("AGGREGATE_ID_MISMATCH")

        if event.event_name == "auction.started":
            await self._apply_started(session, event, auction_id)
        elif event.event_name == "bid.placed":
            await self._apply_bid(session, event, auction_id)
        elif event.event_name == "auction.ended":
            await self._apply_ended(session, event, auction_id)
        else:
            raise PermanentMessageError("UNSUPPORTED_EVENT")

    async def _apply_started(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
        auction_id: UUID,
    ) -> None:
        projection = await session.get(AuctionProjection, auction_id)
        if projection is not None and not should_apply(
            projection.last_aggregate_version,
            event.aggregate_version,
        ):
            return

        if projection is None:
            projection = AuctionProjection(
                auction_id=auction_id,
                product_id=normalize_uuid(_payload_value(event, "productId")),
                status="ACTIVE",
                last_aggregate_version=0,
                needs_enrichment=True,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            session.add(projection)

        projection.product_id = normalize_uuid(_payload_value(event, "productId"))
        projection.seller_id = normalize_uuid(_payload_value(event, "sellerId"))
        projection.start_time = parse_datetime(_payload_value(event, "startTime"))
        projection.end_time = parse_datetime(_payload_value(event, "endTime"))
        if projection.status not in {"ENDED", "CANCELLED"}:
            projection.status = "ACTIVE"
        projection.last_aggregate_version = event.aggregate_version
        projection.needs_enrichment = projection.category_id is None
        projection.updated_at = datetime.now(UTC)

    async def _apply_bid(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
        auction_id: UUID,
    ) -> None:
        projection = await session.get(AuctionProjection, auction_id)
        if projection is not None and not should_apply(
            projection.last_aggregate_version,
            event.aggregate_version,
        ):
            return

        if projection is None:
            projection = AuctionProjection(
                auction_id=auction_id,
                product_id=normalize_uuid(_payload_value(event, "productId")),
                status="ACTIVE",
                last_aggregate_version=0,
                needs_enrichment=True,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            session.add(projection)

        bidder_id = normalize_uuid(_payload_value(event, "newBidderId"))
        bid_id = normalize_uuid(event.event_id)
        existing_bid = await session.get(BidProjection, bid_id)
        if existing_bid is None:
            session.add(
                BidProjection(
                    bid_id=bid_id,
                    auction_id=auction_id,
                    bidder_id=bidder_id,
                    amount=parse_money(_payload_value(event, "currentPrice")),
                    occurred_at=parse_datetime(_payload_value(event, "bidTime")),
                    aggregate_version=event.aggregate_version,
                    created_at=datetime.now(UTC),
                )
            )

        projection.product_id = normalize_uuid(_payload_value(event, "productId"))
        projection.current_price = parse_money(_payload_value(event, "currentPrice"))
        projection.leading_bidder_id = bidder_id
        projection.currency = "VND"
        projection.last_aggregate_version = event.aggregate_version
        projection.needs_enrichment = projection.category_id is None
        projection.updated_at = datetime.now(UTC)

    async def _apply_ended(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
        auction_id: UUID,
    ) -> None:
        projection = await session.get(AuctionProjection, auction_id)
        if projection is not None and not should_apply(
            projection.last_aggregate_version,
            event.aggregate_version,
        ):
            return

        if projection is None:
            projection = AuctionProjection(
                auction_id=auction_id,
                product_id=normalize_uuid(_payload_value(event, "productId")),
                status="ENDED",
                last_aggregate_version=0,
                needs_enrichment=True,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            session.add(projection)

        projection.product_id = normalize_uuid(_payload_value(event, "productId"))
        projection.seller_id = normalize_uuid(_payload_value(event, "sellerId"))
        projection.status = "ENDED"
        projection.winner_id = (
            normalize_uuid(event.payload["winnerId"])
            if event.payload.get("winnerId") is not None
            else None
        )
        projection.final_price = (
            parse_money(event.payload["finalPrice"])
            if event.payload.get("finalPrice") is not None
            else None
        )
        projection.ended_at = parse_datetime(_payload_value(event, "endedAt"))
        projection.currency = "VND"
        projection.last_aggregate_version = event.aggregate_version
        projection.needs_enrichment = projection.category_id is None
        projection.updated_at = datetime.now(UTC)

    async def upsert_rest_snapshot(
        self,
        session: AsyncSession,
        snapshot: dict[str, Any],
    ) -> None:
        auction_id = normalize_uuid(snapshot.get("id"))
        version = snapshot.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 0:
            raise PermanentMessageError("INVALID_AUCTION_VERSION")
        status = snapshot.get("status")
        if status not in AUCTION_STATUSES:
            raise PermanentMessageError("INVALID_AUCTION_STATUS")

        projection = await session.get(AuctionProjection, auction_id)
        if projection is not None and version < projection.last_aggregate_version:
            return

        category_id = (
            normalize_uuid(snapshot["categoryId"])
            if snapshot.get("categoryId") is not None
            else None
        )
        if projection is None:
            projection = AuctionProjection(
                auction_id=auction_id,
                product_id=normalize_uuid(snapshot.get("productId")),
                status=status,
                last_aggregate_version=version,
                needs_enrichment=category_id is None,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            session.add(projection)

        projection.product_id = normalize_uuid(snapshot.get("productId"))
        projection.seller_id = normalize_uuid(snapshot.get("sellerId"))
        projection.category_id = category_id or projection.category_id
        projection.status = status
        projection.start_time = parse_datetime(snapshot.get("startTime"))
        projection.end_time = parse_datetime(snapshot.get("endTime"))
        projection.starting_price = parse_money(snapshot.get("startingPrice"))
        projection.current_price = parse_money(snapshot.get("currentPrice"))
        projection.bid_increment = parse_money(snapshot.get("bidIncrement"))
        projection.currency = snapshot.get("currency")
        projection.leading_bidder_id = (
            normalize_uuid(snapshot["leadingBidderId"])
            if snapshot.get("leadingBidderId") is not None
            else None
        )
        projection.winner_id = (
            normalize_uuid(snapshot["winnerId"]) if snapshot.get("winnerId") is not None else None
        )
        projection.final_price = (
            parse_money(snapshot["finalPrice"]) if snapshot.get("finalPrice") is not None else None
        )
        projection.last_aggregate_version = version
        projection.needs_enrichment = projection.category_id is None
        projection.enriched_at = datetime.now(UTC) if projection.category_id is not None else None
        projection.updated_at = datetime.now(UTC)

    async def insert_rest_bid(
        self,
        session: AsyncSession,
        bid: dict[str, Any],
    ) -> None:
        bid_id = normalize_uuid(bid.get("id"))
        if await session.get(BidProjection, bid_id) is not None:
            return
        session.add(
            BidProjection(
                bid_id=bid_id,
                auction_id=normalize_uuid(bid.get("auctionId")),
                bidder_id=normalize_uuid(bid.get("bidderId")),
                amount=parse_money(bid.get("amount")),
                occurred_at=parse_datetime(bid.get("createdAt")),
                aggregate_version=0,
                created_at=datetime.now(UTC),
            )
        )

    async def list_needs_enrichment(
        self,
        session: AsyncSession,
        limit: int,
    ) -> list[tuple[UUID, UUID]]:
        result = await session.execute(
            select(AuctionProjection.auction_id, AuctionProjection.product_id)
            .where(AuctionProjection.needs_enrichment.is_(True))
            .order_by(AuctionProjection.updated_at)
            .limit(limit)
        )
        return [(auction_id, product_id) for auction_id, product_id in result.all()]

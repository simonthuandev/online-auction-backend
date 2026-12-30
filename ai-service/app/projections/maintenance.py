import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Literal

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings, sqlalchemy_database_url
from app.projections.bootstrap import BootstrapRunner
from app.projections.enrichment import EnrichmentWorker
from app.projections.rest_client import AuctionRestClient, ProductRestClient
from app.projections.vectors import ProductVectorSyncWorker

logger = logging.getLogger("ai_service")
MaintenanceStatus = Literal["pending", "running", "ready", "degraded", "disabled"]


class ProjectionMaintenance:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.bootstrap_status: MaintenanceStatus = "pending"
        self.enrichment_status: MaintenanceStatus = "pending"
        self._tasks: set[asyncio.Task[None]] = set()
        self._engine = create_async_engine(
            sqlalchemy_database_url(settings.ai_database_url),
            pool_pre_ping=True,
            connect_args={
                "connect_timeout": settings.db_connect_timeout_seconds,
            },
        )
        self._session_factory = async_sessionmaker(
            self._engine,
            expire_on_commit=False,
        )
        self._auction_client = AuctionRestClient(
            settings.auction_service_url,
            timeout_seconds=settings.ai_source_timeout_seconds,
            retry_count=settings.ai_source_retry_count,
            retry_backoff_seconds=settings.ai_source_retry_backoff_seconds,
        )
        self._product_client = ProductRestClient(
            settings.product_service_url,
            timeout_seconds=settings.ai_source_timeout_seconds,
            retry_count=settings.ai_source_retry_count,
            retry_backoff_seconds=settings.ai_source_retry_backoff_seconds,
        )
        self._bootstrap = BootstrapRunner(
            self._session_factory,
            self._auction_client,
            page_size=settings.ai_auction_page_size,
        )
        self._enrichment = EnrichmentWorker(
            self._session_factory,
            self._product_client,
            cache_ttl_seconds=settings.ai_category_cache_ttl_seconds,
            max_per_cycle=settings.ai_enrichment_max_per_cycle,
        )
        self._vector_sync = ProductVectorSyncWorker(
            self._session_factory,
            self._product_client,
        )

    async def start(self) -> None:
        if self.settings.ai_bootstrap_enabled:
            self._tasks.add(
                asyncio.create_task(self._bootstrap_loop(), name="projection-bootstrap")
            )
        else:
            self.bootstrap_status = "disabled"
        if self.settings.ai_enrichment_enabled:
            self._tasks.add(
                asyncio.create_task(
                    self._enrichment_loop(),
                    name="projection-enrichment",
                )
            )
        else:
            self.enrichment_status = "disabled"

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._engine.dispose()

    async def run_bootstrap_once(self) -> int:
        self.bootstrap_status = "running"
        try:
            count = await self._bootstrap.run_once()
        except Exception:
            self.bootstrap_status = "degraded"
            raise
        self.bootstrap_status = "ready"
        return count

    async def run_enrichment_once(self) -> int:
        self.enrichment_status = "running"
        try:
            count = await self._enrichment.run_once()
        except Exception:
            self.enrichment_status = "degraded"
            raise
        self.enrichment_status = "ready"
        try:
            synced = await self._vector_sync.run_once()
            if synced > 0:
                logger.info("product_vectors_synced", extra={"count": synced})
        except Exception as error:
            logger.warning(
                "product_vector_sync_failed",
                extra={"reason_type": type(error).__name__},
            )
        return count

    async def _loop(
        self,
        operation: Callable[[], Awaitable[int]],
        *,
        interval_seconds: float,
        retry_backoff_seconds: float,
        status_name: str,
    ) -> None:
        while True:
            try:
                count = await operation()
                logger.info(
                    "projection_maintenance_completed",
                    extra={"kind": status_name, "count": count},
                )
                await asyncio.sleep(interval_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning(
                    "projection_maintenance_failed",
                    extra={
                        "kind": status_name,
                        "reason_type": type(error).__name__,
                    },
                )
                await asyncio.sleep(retry_backoff_seconds)

    async def _bootstrap_loop(self) -> None:
        await self._loop(
            self.run_bootstrap_once,
            interval_seconds=self.settings.ai_bootstrap_interval_seconds,
            retry_backoff_seconds=self.settings.ai_bootstrap_retry_backoff_seconds,
            status_name="bootstrap",
        )

    async def _enrichment_loop(self) -> None:
        await self._loop(
            self.run_enrichment_once,
            interval_seconds=self.settings.ai_enrichment_interval_seconds,
            retry_backoff_seconds=self.settings.ai_enrichment_retry_backoff_seconds,
            status_name="enrichment",
        )

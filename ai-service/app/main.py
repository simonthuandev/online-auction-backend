import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.config import Settings, get_settings
from app.errors import handle_http_exception, handle_unexpected_exception, handle_validation_error
from app.fraud.post_auction import register_post_auction_fraud_handlers
from app.fraud.realtime import register_realtime_fraud_handlers
from app.fraud.routes import FraudCaseRepository
from app.fraud.routes import router as fraud_router
from app.logging_config import configure_logging
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.registry import EventHandlerRegistry
from app.messaging.relay import OutboxRelay
from app.projections.handlers import register_projection_handlers
from app.projections.maintenance import ProjectionMaintenance
from app.projections.rest_client import AuctionRestClient, ProductRestClient
from app.recommend.fallback import RecommendationService
from app.recommend.routes import router as recommendation_router
from app.routers.events import router as events_router
from app.routers.health import router as health_router

logger = logging.getLogger("ai_service")


def request_id_from_header(value: str | None) -> str:
    if value:
        try:
            return str(UUID(value))
        except ValueError:
            pass
    return str(uuid4())


def create_app(settings_loader: Callable[[], Settings] = get_settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        settings = settings_loader()
        application.state.settings = settings
        application.title = settings.service_name
        application.version = settings.service_version
        configure_logging(settings)
        registry = EventHandlerRegistry()
        register_projection_handlers(registry)
        application.state.realtime_fraud_scorer = register_realtime_fraud_handlers(
            registry,
            settings,
        )
        application.state.post_auction_fraud_scorer = register_post_auction_fraud_handlers(
            registry,
            settings,
        )
        consumer = RabbitMQConsumer(settings, registry)
        application.state.consumer = consumer
        if not hasattr(application.state, "fraud_repository"):
            application.state.fraud_repository = FraudCaseRepository(consumer._session_factory)
        relay = OutboxRelay(settings)
        application.state.relay = relay
        maintenance = ProjectionMaintenance(settings)
        application.state.projection_maintenance = maintenance
        # Live recommendation checks share this pool across concurrent API calls.
        async with httpx.AsyncClient(
            timeout=settings.ai_source_timeout_seconds,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=50),
        ) as http:
            application.state.recommendation_service = RecommendationService(
                AuctionRestClient(
                    settings.auction_service_url,
                    timeout_seconds=settings.ai_source_timeout_seconds,
                    retry_count=settings.ai_source_retry_count,
                    retry_backoff_seconds=settings.ai_source_retry_backoff_seconds,
                    client=http,
                ),
                ProductRestClient(
                    settings.product_service_url,
                    timeout_seconds=settings.ai_source_timeout_seconds,
                    retry_count=settings.ai_source_retry_count,
                    retry_backoff_seconds=settings.ai_source_retry_backoff_seconds,
                    client=http,
                ),
            )
            await maintenance.start()
            await consumer.start()
            await relay.start()
            logger.info("service_started", extra={"service": settings.service_name})
            try:
                yield
            finally:
                await relay.stop()
                await consumer.stop()
                await maintenance.stop()

    application = FastAPI(
        title="AI Service",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.include_router(health_router)
    application.include_router(events_router)
    application.include_router(recommendation_router)
    application.include_router(fraud_router)
    application.add_exception_handler(HTTPException, handle_http_exception)
    application.add_exception_handler(RequestValidationError, handle_validation_error)
    application.add_exception_handler(Exception, handle_unexpected_exception)

    @application.middleware("http")
    async def attach_request_id(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = request_id_from_header(request.headers.get("x-request-id"))
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        logger.info(
            "http_request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
            },
        )
        return response

    return application


app = create_app()

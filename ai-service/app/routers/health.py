from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db import check_readiness
from app.errors import error_content

router = APIRouter()


@router.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/fraud")
def fraud_health(request: Request) -> dict[str, Any]:
    post_scorer = getattr(request.app.state, "post_auction_fraud_scorer", None)
    realtime_scorer = getattr(request.app.state, "realtime_fraud_scorer", None)
    scorer = post_scorer if post_scorer is not None else realtime_scorer
    if scorer is None:
        return {
            "activeScorer": "rules-v1",
            "mode": "rules",
            "schemaVersion": "rules-v1",
            "lastFallbackReason": "scorer_not_initialized",
        }
    artifact = getattr(scorer, "artifact", None)
    return {
        "activeScorer": scorer.active_scorer,
        "mode": "model" if artifact is not None else "rules",
        "schemaVersion": artifact.schema_version if artifact is not None else "rules-v1",
        "lastFallbackReason": scorer.last_fallback_reason,
    }


@router.get("/readyz")
def readiness(request: Request) -> Any:
    settings = request.app.state.settings
    request_id = request.state.request_id
    if check_readiness(settings, request_id):
        consumer = getattr(request.app.state, "consumer", None)
        broker = consumer.broker_status if consumer is not None else "disabled"
        relay = getattr(request.app.state, "relay", None)
        relay_status = relay.broker_status if relay is not None else "disabled"
        maintenance = getattr(request.app.state, "projection_maintenance", None)
        bootstrap = maintenance.bootstrap_status if maintenance is not None else "disabled"
        status = (
            "ready"
            if broker in {"ready", "disabled"}
            and relay_status in {"ready", "disabled"}
            and bootstrap in {"ready", "disabled"}
            else "degraded"
        )
        return {
            "status": status,
            "dependencies": {
                "database": "ready",
                "broker": (
                    "ready"
                    if broker in {"ready", "disabled"} and relay_status in {"ready", "disabled"}
                    else "degraded"
                ),
                "relay": relay_status,
                "bootstrap": bootstrap,
            },
        }
    return JSONResponse(
        status_code=503,
        content=error_content(request, "SERVICE_NOT_READY", "Service is not ready"),
    )

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.messaging.errors import PermanentMessageError


@dataclass(frozen=True)
class RetryDecision:
    target: Literal["retry", "dlq"]
    next_retry_count: int


def retry_count_from_headers(headers: Mapping[str, Any] | None) -> int:
    if headers is None:
        return 0
    try:
        retry_count = int(headers.get("x-retry-count", 0))
    except (TypeError, ValueError):
        return 0
    return max(retry_count, 0)


def decide_retry(
    error: Exception,
    retry_count: int,
    *,
    max_retries: int,
) -> RetryDecision:
    next_retry_count = retry_count + 1
    if isinstance(error, PermanentMessageError) or retry_count >= max_retries:
        return RetryDecision(target="dlq", next_retry_count=next_retry_count)
    return RetryDecision(target="retry", next_retry_count=next_retry_count)

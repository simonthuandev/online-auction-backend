import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import httpx


class SourceRestError(Exception):
    pass


class SourceNotFoundError(SourceRestError):
    pass


class SourceTimeoutError(SourceRestError):
    pass


class SourceResponseError(SourceRestError):
    pass


class RestSourceClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float,
        retry_count: int,
        retry_backoff_seconds: float,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._retry_count = retry_count
        self._retry_backoff = retry_backoff_seconds
        self._client = client
        self._owns_client = client is None

    async def _request(
        self,
        path: str,
        *,
        correlation_id: UUID,
        params: dict[str, str | int | float | bool | None] | None = None,
    ) -> Any:
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout),
        )
        try:
            return await self._retry(
                lambda: client.get(
                    self._base_url + path,
                    params=params,
                    headers={"x-correlation-id": str(correlation_id)},
                )
            )
        finally:
            if self._owns_client:
                await client.aclose()

    async def _retry(
        self,
        request: Callable[[], Awaitable[httpx.Response]],
    ) -> Any:
        for attempt in range(self._retry_count + 1):
            try:
                response = await request()
            except httpx.TimeoutException as error:
                if attempt == self._retry_count:
                    raise SourceTimeoutError("source request timed out") from error
            except httpx.RequestError as error:
                if attempt == self._retry_count:
                    raise SourceRestError("source request failed") from error
            else:
                if response.status_code == 404:
                    raise SourceNotFoundError("source resource not found")
                if response.status_code >= 500:
                    if attempt == self._retry_count:
                        raise SourceRestError(f"source returned status {response.status_code}")
                elif response.status_code >= 400:
                    raise SourceResponseError(f"source returned status {response.status_code}")
                else:
                    try:
                        return response.json()
                    except ValueError as error:
                        raise SourceResponseError("source returned invalid JSON") from error

            await asyncio.sleep(self._retry_backoff * (2**attempt))

        raise SourceRestError("source request exhausted")


class AuctionRestClient(RestSourceClient):
    async def get_auction(self, auction_id: UUID, *, correlation_id: UUID) -> dict[str, Any]:
        response = await self._request(f"/auctions/{auction_id}", correlation_id=correlation_id)
        if not isinstance(response, dict):
            raise SourceResponseError("auction response is not an object")
        return response

    async def list_auctions(
        self,
        *,
        status: str,
        sort: str,
        page: int,
        page_size: int,
        correlation_id: UUID,
        category_id: UUID | None = None,
    ) -> dict[str, Any]:
        response = await self._request(
            "/auctions",
            correlation_id=correlation_id,
            params={
                "status": status,
                "sort": sort,
                "page": page,
                "pageSize": page_size,
                **({"categoryId": str(category_id)} if category_id is not None else {}),
            },
        )
        if not isinstance(response, dict):
            raise SourceResponseError("auction page is not an object")
        return response

    async def list_bids(
        self,
        *,
        auction_id: UUID,
        page: int,
        page_size: int,
        correlation_id: UUID,
    ) -> dict[str, Any]:
        response = await self._request(
            f"/auctions/{auction_id}/bids",
            correlation_id=correlation_id,
            params={"page": page, "pageSize": page_size},
        )
        if not isinstance(response, dict):
            raise SourceResponseError("bid page is not an object")
        return response


class ProductRestClient(RestSourceClient):
    async def get_product(
        self,
        product_id: UUID,
        *,
        correlation_id: UUID,
    ) -> dict[str, Any]:
        response = await self._request(
            f"/products/{product_id}",
            correlation_id=correlation_id,
        )
        if not isinstance(response, dict):
            raise SourceResponseError("product response is not an object")
        return response

    async def get_category(
        self,
        product_id: UUID,
        *,
        correlation_id: UUID,
    ) -> UUID:
        response = await self.get_product(product_id, correlation_id=correlation_id)
        category_id = response.get("categoryId")
        category = response.get("category")
        if category_id is None and isinstance(category, dict):
            category_id = category.get("id")
        if not isinstance(category_id, str):
            raise SourceResponseError("product category is missing")
        try:
            return UUID(category_id)
        except ValueError as error:
            raise SourceResponseError("product category is invalid") from error

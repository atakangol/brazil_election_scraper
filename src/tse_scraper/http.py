"""Async HTTP client with shared token-bucket rate limit and 304 helpers."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)


class TokenBucket:
    """Simple async token bucket (requests per second)."""

    def __init__(self, rate: float, capacity: float | None = None) -> None:
        self.rate = max(0.1, rate)
        self.capacity = capacity if capacity is not None else max(1.0, rate)
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, tokens: float = 1.0) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self.updated
                self.updated = now
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                if self.tokens >= tokens:
                    self.tokens -= tokens
                    return
                need = tokens - self.tokens
                wait = need / self.rate
            await asyncio.sleep(wait)


@dataclass
class FetchResult:
    status: int
    url: str
    content: bytes | None
    etag: str | None
    last_modified: str | None
    not_modified: bool = False


class RateLimitedClient:
    def __init__(
        self,
        *,
        rate: float,
        user_agent: str,
        timeout: float = 30.0,
    ) -> None:
        self.bucket = TokenBucket(rate=rate, capacity=min(rate, 20.0))
        self._client = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept": "*/*"},
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            http2=False,
        )
        self.requests_total = 0
        self.errors_total = 0
        self.retries = 3

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> FetchResult:
        """GET with rate limiting and retries for transport errors / 5xx / 429."""
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        resp = None
        last_err: str | None = None
        for attempt in range(self.retries + 1):
            await self.bucket.acquire()
            self.requests_total += 1
            try:
                resp = await self._client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                self.errors_total += 1
                last_err = f"{type(exc).__name__}: {exc}".rstrip(": ")
                resp = None
            else:
                if resp.status_code == 429:
                    self.errors_total += 1
                    last_err = "HTTP 429 (rate limited)"
                    await asyncio.sleep(10.0 * (attempt + 1))
                    continue
                if resp.status_code >= 500:
                    self.errors_total += 1
                    last_err = f"HTTP {resp.status_code}"
                else:
                    break
            if attempt < self.retries:
                await asyncio.sleep(1.0 * (2**attempt))

        if resp is None:
            log.warning("HTTP error after %d attempts %s: %s", self.retries + 1, url, last_err)
            return FetchResult(
                status=0,
                url=url,
                content=None,
                etag=None,
                last_modified=None,
            )

        if resp.status_code == 304:
            return FetchResult(
                status=304,
                url=url,
                content=None,
                etag=etag,
                last_modified=last_modified,
                not_modified=True,
            )

        return FetchResult(
            status=resp.status_code,
            url=str(resp.url),
            content=resp.content if resp.status_code == 200 else None,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
        )

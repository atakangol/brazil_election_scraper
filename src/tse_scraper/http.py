"""Async HTTP client with an adaptive (AIMD) per-node rate limit and 304 helpers."""

from __future__ import annotations

import asyncio
import collections
import logging
import random
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Callable

import httpx

from tse_scraper.timeutil import utc_now_iso

log = logging.getLogger(__name__)

HARD_CAP_RPS = 98.0
MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 30.0
MAX_RETRY_AFTER_S = 120.0


class TokenBucket:
    """Simple async token bucket (requests per second); rate is adjustable."""

    def __init__(
        self,
        rate: float,
        capacity: float | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self.rate = max(0.1, rate)
        self.capacity = capacity if capacity is not None else max(1.0, rate)
        self.tokens = self.capacity
        self.updated = clock()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self.updated
        self.updated = now
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)

    def set_rate(self, rate: float) -> None:
        self._refill()
        self.rate = max(0.1, rate)
        self.capacity = max(1.0, min(self.rate, 20.0))
        self.tokens = min(self.tokens, self.capacity)

    async def acquire(self, tokens: float = 1.0) -> None:
        while True:
            async with self._lock:
                self._refill()
                if self.tokens >= tokens:
                    self.tokens -= tokens
                    return
                need = tokens - self.tokens
                wait = need / self.rate
            await asyncio.sleep(wait)


class AdaptiveLimiter:
    """
    AIMD limiter: halve on throttling (at most once per ``decrease_cooldown_s``,
    floor ``floor``), +``step`` req/s after each clean ``window_s`` up to target.
    ``Retry-After`` pauses every request on this node.
    """

    def __init__(
        self,
        target_rate: float,
        *,
        floor: float = 5.0,
        hard_cap: float = HARD_CAP_RPS,
        window_s: float = 30.0,
        step: float = 2.0,
        decrease_cooldown_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self.target = max(0.1, min(target_rate, hard_cap))
        self.floor = min(floor, self.target)
        self.window_s = window_s
        self.step = step
        self.decrease_cooldown_s = decrease_cooldown_s
        self.rate = self.target
        self.bucket = TokenBucket(
            self.rate, capacity=max(1.0, min(self.rate, 20.0)), clock=clock
        )
        self._window_start = clock()
        self._last_decrease = float("-inf")
        self.pause_until = 0.0

    def _set_rate(self, rate: float) -> None:
        if rate != self.rate:
            self.rate = rate
            self.bucket.set_rate(rate)

    def tick(self) -> None:
        """Apply additive increase if a full window passed without throttling."""
        now = self._clock()
        if now - self._window_start >= self.window_s:
            if self.rate < self.target:
                new = min(self.target, self.rate + self.step)
                log.info("rate limit up %.1f -> %.1f req/s", self.rate, new)
                self._set_rate(new)
            self._window_start = now

    def on_throttle(self, retry_after: float | None = None, reason: str = "") -> None:
        now = self._clock()
        self._window_start = now
        if now - self._last_decrease >= self.decrease_cooldown_s:
            new = max(self.floor, self.rate / 2)
            if new < self.rate:
                log.warning(
                    "throttled (%s): rate limit %.1f -> %.1f req/s",
                    reason or "?",
                    self.rate,
                    new,
                )
            self._set_rate(new)
            self._last_decrease = now
        if retry_after and retry_after > 0:
            self.pause_until = max(
                self.pause_until, now + min(retry_after, MAX_RETRY_AFTER_S)
            )

    async def acquire(self) -> None:
        self.tick()
        wait = self.pause_until - self._clock()
        if wait > 0:
            await asyncio.sleep(wait)
        await self.bucket.acquire()


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


@dataclass
class FetchResult:
    status: int
    url: str
    content: bytes | None
    etag: str | None
    last_modified: str | None
    not_modified: bool = False
    # True when every attempt failed with throttling / timeouts / 5xx:
    # callers should retry on a later cycle without counting an attempt.
    transient: bool = False
    date_header: str | None = None
    error: str | None = None


class RateLimitedClient:
    def __init__(
        self,
        *,
        rate: float,
        user_agent: str,
        timeout: float = 30.0,
        throttle_on_403: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.limiter = AdaptiveLimiter(rate)
        self._client = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept": "*/*"},
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            http2=False,
            transport=transport,
        )
        self.throttle_statuses = frozenset({429, 503} | ({403} if throttle_on_403 else set()))
        self.requests_total = 0
        self.errors_total = 0
        self.last_success_mono: float | None = None
        self.last_success_utc: str | None = None
        self._error_times: collections.deque[float] = collections.deque(maxlen=200_000)
        self._logged_403 = 0

    @property
    def current_rate_limit(self) -> float:
        return self.limiter.rate

    def errors_in_last(self, seconds: float) -> int:
        cutoff = time.monotonic() - seconds
        while self._error_times and self._error_times[0] < cutoff:
            self._error_times.popleft()
        return len(self._error_times)

    def _note_error(self) -> None:
        self.errors_total += 1
        self._error_times.append(time.monotonic())

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> FetchResult:
        """GET with adaptive rate limiting; retries throttling / timeouts / 5xx."""
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        resp: httpx.Response | None = None
        last_err: str | None = None
        transient = False
        for attempt in range(MAX_ATTEMPTS):
            await self.limiter.acquire()
            self.requests_total += 1
            transient = False
            try:
                resp = await self._client.get(url, headers=headers)
            except httpx.TimeoutException as exc:
                self._note_error()
                self.limiter.on_throttle(reason=type(exc).__name__)
                last_err = f"{type(exc).__name__}: {exc}".rstrip(": ")
                resp = None
                transient = True
            except httpx.HTTPError as exc:
                self._note_error()
                last_err = f"{type(exc).__name__}: {exc}".rstrip(": ")
                resp = None
                transient = True
            else:
                code = resp.status_code
                if code in self.throttle_statuses:
                    self._note_error()
                    self.limiter.on_throttle(
                        _parse_retry_after(resp.headers.get("Retry-After")),
                        reason=f"HTTP {code}",
                    )
                    last_err = f"HTTP {code}"
                    transient = True
                    if code == 403 and self._logged_403 < 5:
                        self._logged_403 += 1
                        log.warning("HTTP 403 (treated as throttling) %s", url)
                elif code >= 500:
                    self._note_error()
                    last_err = f"HTTP {code}"
                    transient = True
                else:
                    if code in (200, 304):
                        self.last_success_mono = time.monotonic()
                        self.last_success_utc = utc_now_iso()
                    break
            if attempt < MAX_ATTEMPTS - 1:
                await asyncio.sleep(
                    random.uniform(0, min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2**attempt))
                )

        if resp is None:
            return FetchResult(
                status=0,
                url=url,
                content=None,
                etag=None,
                last_modified=None,
                transient=True,
                error=last_err,
            )

        date_header = resp.headers.get("Date")
        if resp.status_code == 304:
            return FetchResult(
                status=304,
                url=url,
                content=None,
                etag=etag,
                last_modified=last_modified,
                not_modified=True,
                date_header=date_header,
            )

        return FetchResult(
            status=resp.status_code,
            url=str(resp.url),
            content=resp.content if resp.status_code == 200 else None,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
            transient=transient,
            date_header=date_header,
            error=last_err if transient or resp.status_code not in (200, 304) else None,
        )

"""Compare local UTC against TSE's HTTP ``Date`` header."""

from __future__ import annotations

import asyncio
import logging
import time
from email.utils import parsedate_to_datetime

from tse_scraper.config import ELE_C_URL
from tse_scraper.http import RateLimitedClient

log = logging.getLogger(__name__)

MAX_OFFSET_S = 2.0
CHECK_INTERVAL_S = 600.0


async def measure_offset(client: RateLimitedClient, url: str = ELE_C_URL) -> float | None:
    """
    Seconds the local clock is ahead (+) or behind (-) TSE. ``Date`` has 1 s
    resolution, so the server time is taken as the middle of that second.
    """
    t0 = time.time()
    result = await client.get(url)
    t1 = time.time()
    if not result.date_header:
        return None
    try:
        server = parsedate_to_datetime(result.date_header).timestamp() + 0.5
    except (TypeError, ValueError):
        return None
    return (t0 + t1) / 2 - server


async def check_clock(client: RateLimitedClient, state) -> float | None:
    offset = await measure_offset(client)
    if offset is None:
        log.warning("clock check: no usable Date header from TSE")
        return None
    state.clock_offset_s = round(offset, 3)
    if abs(offset) > MAX_OFFSET_S:
        log.warning(
            "clock check: local clock is %+.2f s vs TSE (> %.0f s). Resync time "
            "(Windows: w32tm /resync, Linux: timedatectl)",
            offset,
            MAX_OFFSET_S,
        )
    else:
        log.info("clock check: offset vs TSE %+.2f s", offset)
    return offset


async def clock_loop(client: RateLimitedClient, state, interval_s: float = CHECK_INTERVAL_S) -> None:
    while True:
        await asyncio.sleep(interval_s)
        try:
            await check_clock(client, state)
        except Exception:
            log.exception("clock check failed")

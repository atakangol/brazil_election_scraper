"""Orchestrate watcher + worker pool."""

from __future__ import annotations

import asyncio
import logging
import signal

from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.ele_c import refresh_settings_from_ele_c
from tse_scraper.http import RateLimitedClient
from tse_scraper.models import SectionKey, SectionQueueItem
from tse_scraper.watcher import Ea16Watcher
from tse_scraper.worker import DownloadWorker

log = logging.getLogger(__name__)


async def run_collector(settings: Settings, *, refresh_ele_c: bool = True) -> None:
    settings.ensure_dirs()
    if refresh_ele_c:
        settings = await refresh_settings_from_ele_c(settings)

    log.info(
        "Starting collector round=%s pleito=%s election=%s cycle=%s rps=%.1f workers=%d ufs=%d",
        settings.round,
        settings.pleito,
        settings.election,
        settings.cycle,
        settings.effective_rps,
        settings.workers,
        len(settings.ufs),
    )

    db = Database(settings.db_path)
    await db.connect()
    await db.set_meta(
        "run_config",
        (
            f"round={settings.round};pleito={settings.pleito};"
            f"election={settings.election};cycle={settings.cycle}"
        ),
    )

    client = RateLimitedClient(
        rate=settings.effective_rps,
        user_agent=settings.user_agent,
    )
    # Unbounded so EA16 polling never blocks on a download backlog.
    queue: asyncio.Queue[SectionQueueItem | None] = asyncio.Queue()
    inflight: set[SectionKey] = set()

    watcher = Ea16Watcher(settings, client, db, queue, inflight)
    workers = [
        DownloadWorker(i, settings, client, db, queue, inflight)
        for i in range(settings.workers)
    ]
    log.info("Started %d download workers", settings.workers)

    stop_event = asyncio.Event()

    def _ask_stop() -> None:
        log.info("Shutdown requested…")
        stop_event.set()
        watcher.stop()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _ask_stop)
        except (NotImplementedError, RuntimeError):
            # Windows ProactorEventLoop: rely on KeyboardInterrupt
            pass

    worker_tasks = [
        asyncio.create_task(w.run(), name=f"worker-{i}")
        for i, w in enumerate(workers)
    ]
    watcher_task = asyncio.create_task(watcher.run(), name="watcher")
    progress_task = asyncio.create_task(
        _progress_loop(db, client, queue, interval_s=30.0), name="progress"
    )

    try:
        await watcher_task
        await queue.join()
    except asyncio.CancelledError:
        watcher.stop()
        raise
    finally:
        watcher.stop()
        progress_task.cancel()
        for _ in workers:
            await queue.put(None)
        await asyncio.gather(*worker_tasks, progress_task, return_exceptions=True)
        if not watcher_task.done():
            watcher_task.cancel()
            await asyncio.gather(watcher_task, return_exceptions=True)
        await client.aclose()
        await db.close()
        log.info("Collector stopped")


async def _progress_loop(
    db: Database,
    client: RateLimitedClient,
    queue: asyncio.Queue,
    *,
    interval_s: float,
) -> None:
    last_reqs = client.requests_total
    last_bu = None
    while True:
        await asyncio.sleep(interval_s)
        try:
            counts = await db.status_counts()
        except Exception:
            continue
        reqs = client.requests_total
        rps = (reqs - last_reqs) / interval_s
        last_reqs = reqs
        bu = counts["bu_results"]
        delta_bu = "" if last_bu is None else f" (+{bu - last_bu})"
        last_bu = bu
        log.info(
            "progress: queue=%d bu_done=%d%s ea18=%d sections=%d http=%.1f req/s errors=%d",
            queue.qsize(),
            bu,
            delta_bu,
            counts["ea18_hashes"],
            counts["sections_seen"],
            rps,
            client.errors_total,
        )

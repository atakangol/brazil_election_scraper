"""Orchestrate watcher + worker pool."""

from __future__ import annotations

import asyncio
import logging
import signal
import time
from pathlib import Path

from tse_scraper.clock import check_clock, clock_loop
from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.ele_c import refresh_settings_from_ele_c
from tse_scraper.http import RateLimitedClient
from tse_scraper.models import SectionKey, SectionQueueItem
from tse_scraper.status import (
    NodeState,
    Webhook,
    fetch_public_ip,
    status_path,
    write_json_atomic,
)
from tse_scraper.timeutil import utc_now_iso
from tse_scraper.watcher import Ea16Watcher
from tse_scraper.worker import DownloadWorker

log = logging.getLogger(__name__)


class StartupError(RuntimeError):
    """Refuse to start (e.g. shard layout differs from the one stored in the DB)."""


async def run_collector(
    settings: Settings,
    *,
    refresh_ele_c: bool = True,
    seed_from: list[Path] | None = None,
    force: bool = False,
) -> None:
    settings.ensure_dirs()
    if refresh_ele_c:
        settings = await refresh_settings_from_ele_c(settings)

    shard = settings.shard_filter
    db = Database(settings.db_path, node_id=settings.node_id)
    await db.connect()
    mismatches = await db.check_shard_meta(shard, settings.node_id)
    if mismatches and not force:
        await db.close()
        raise StartupError(
            f"Shard layout of {settings.db_path} differs from the flags "
            f"({'; '.join(mismatches)}). Use the original flags, another "
            "--data-dir, or --force."
        )
    if mismatches:
        log.warning("--force: overriding stored layout (%s)", "; ".join(mismatches))
    await db.write_shard_meta(shard, settings.node_id)
    await db.set_meta(
        "run_config",
        (
            f"round={settings.round};pleito={settings.pleito};"
            f"election={settings.election};cycle={settings.cycle}"
        ),
    )

    for path in seed_from or []:
        counts = await db.seed_from(path, shard)
        log.info(
            "seeded from %s: %s",
            path,
            ", ".join(f"{t}={n}" for t, n in counts.items()),
        )

    client = RateLimitedClient(
        rate=settings.effective_rps,
        user_agent=settings.user_agent,
        throttle_on_403=settings.throttle_on_403,
    )
    state = NodeState(node_id=settings.node_id, shards=shard.spec)
    state.public_ip = await fetch_public_ip()
    try:
        await check_clock(client, state)
    except Exception:
        log.exception("clock check failed")

    log.info("=" * 60)
    log.info("node_id   : %s", settings.node_id)
    log.info("shards    : %s (N=%d)", shard.spec, shard.n)
    log.info("data dir  : %s", settings.data_dir.resolve())
    log.info("public IP : %s", state.public_ip or "unknown")
    log.info(
        "clock     : %s",
        "unknown" if state.clock_offset_s is None else f"{state.clock_offset_s:+.2f} s vs TSE",
    )
    log.info("=" * 60)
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
        _progress_loop(db, client, queue, settings, state, interval_s=30.0),
        name="progress",
    )
    clock_task = asyncio.create_task(clock_loop(client, state), name="clock")

    try:
        await watcher_task
        await queue.join()
    except asyncio.CancelledError:
        watcher.stop()
        raise
    finally:
        watcher.stop()
        progress_task.cancel()
        clock_task.cancel()
        for _ in workers:
            await queue.put(None)
        await asyncio.gather(
            *worker_tasks, progress_task, clock_task, return_exceptions=True
        )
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
    settings: Settings,
    state: NodeState,
    *,
    interval_s: float,
) -> None:
    last_reqs = client.requests_total
    last_bu = None
    hb_path = status_path(settings.status_dir, settings.node_id)
    webhook = Webhook()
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
            "progress: queue=%d bu_done=%d%s ea18=%d sections=%d http=%.1f req/s "
            "limit=%.1f errors=%d",
            queue.qsize(),
            bu,
            delta_bu,
            counts["ea18_hashes"],
            counts["sections_seen"],
            rps,
            client.current_rate_limit,
            client.errors_total,
        )

        status = {
            "node_id": state.node_id,
            "shards": state.shards,
            "utc": utc_now_iso(),
            "req_per_s": round(rps, 2),
            "current_rate_limit": round(client.current_rate_limit, 2),
            "queue_len": queue.qsize(),
            "sections_done": counts["sections_done"],
            "revisions": counts["revisions"],
            "errors_5m": client.errors_in_last(300.0),
            "last_success_utc": client.last_success_utc,
            "clock_offset_s": state.clock_offset_s,
            "public_ip": state.public_ip,
        }
        write_json_atomic(hb_path, status)

        last_ok = client.last_success_mono or state.started_mono
        await webhook.maybe_post(status, seconds_since_success=time.monotonic() - last_ok)

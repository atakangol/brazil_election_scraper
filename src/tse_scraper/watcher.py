"""EA16 UF watcher: poll monitoring files and enqueue ready sections."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.http import RateLimitedClient
from tse_scraper.models import SectionKey, SectionQueueItem
from tse_scraper.sharding import ShardFilter
from tse_scraper.timeutil import parse_iso, utc_now_iso
from tse_scraper.urls import ea16_url

log = logging.getLogger(__name__)


def iter_sections_from_ea16(payload: dict) -> list[tuple[SectionKey, str | None, str | None, str | None]]:
    """
    Walk EA16 JSON. Structure (typical):
      abr[0].mu[].cd, mu[].z[].cd, z[].s[].ns|n, s[].da, s[].ha, s[].nsp (principal)
    Field names vary slightly across cycles; tolerate common aliases.
    """
    out: list[tuple[SectionKey, str | None, str | None, str | None]] = []
    abr_list = payload.get("abr") or []
    for abr in abr_list:
        uf = str(abr.get("cd") or abr.get("sg") or "").upper()
        for mu in abr.get("mu") or []:
            muni = str(mu.get("cd") or "").zfill(5)
            # 2026 live files use zon/sec; older docs used z/s
            zones = mu.get("zon") or mu.get("z") or []
            for z in zones:
                zone = str(z.get("cd") or z.get("nz") or "").zfill(4)
                sections = z.get("sec") or z.get("s") or []
                for s in sections:
                    sec_raw = s.get("ns") or s.get("n") or s.get("cd")
                    if sec_raw is None:
                        continue
                    section = str(sec_raw).zfill(4)
                    da = s.get("da") or None
                    ha = s.get("ha") or None
                    if isinstance(da, str) and not da.strip():
                        da = None
                    if isinstance(ha, str) and not ha.strip():
                        ha = None
                    principal = s.get("nsp") or s.get("nspri") or s.get("pri")
                    if principal is not None:
                        principal = str(principal).zfill(4)
                    key = SectionKey(uf, muni, zone, section)
                    out.append((key, da, ha, principal))
    return out


MAX_FETCH_ATTEMPTS = 8
RETRY_AFTER_S = 300.0


def _older_than(iso: str | None, seconds: float) -> bool:
    then = parse_iso(iso)
    if then is None:
        return True
    return (datetime.now(timezone.utc) - then).total_seconds() >= seconds


class Ea16Watcher:
    def __init__(
        self,
        settings: Settings,
        client: RateLimitedClient,
        db: Database,
        queue: asyncio.Queue[SectionQueueItem | None],
        inflight: set[SectionKey] | None = None,
    ) -> None:
        self.settings = settings
        self.client = client
        self.db = db
        self.queue = queue
        self.inflight = inflight if inflight is not None else set()
        self.shard: ShardFilter = settings.shard_filter
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        log.info(
            "EA16 watcher started ufs=%d interval=%ss",
            len(self.settings.ufs),
            self.settings.ea16_interval_s,
        )
        while not self._stop.is_set():
            cycle_start = utc_now_iso()
            enqueued = 0
            for uf in self.settings.ufs:
                if self._stop.is_set():
                    break
                try:
                    enqueued += await self._poll_uf(uf)
                except Exception:
                    log.exception("EA16 poll failed for %s", uf)
            await self.db.set_meta("last_ea16_cycle_at", cycle_start)
            log.info("EA16 cycle done enqueued=%d at %s", enqueued, cycle_start)
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.ea16_interval_s
                )
            except asyncio.TimeoutError:
                pass

    async def _poll_uf(self, uf: str) -> int:
        url = ea16_url(self.settings, uf)
        state = await self.db.get_ea16_state(uf)
        result = await self.client.get(
            url,
            etag=(state or {}).get("etag"),
            last_modified=(state or {}).get("last_modified"),
        )
        polled_at = utc_now_iso()
        raw_path = self.settings.raw_dir / "ea16" / f"{uf.lower()}.json"

        if result.not_modified:
            await self.db.upsert_ea16_state(
                uf,
                etag=(state or {}).get("etag"),
                last_modified=(state or {}).get("last_modified"),
                polled_at=polled_at,
            )
            # Unchanged upstream, but we still reconcile from the cached copy
            # so failed / unfinished sections get re-queued.
            if not raw_path.is_file():
                return 0
            payload = json.loads(raw_path.read_bytes().decode("utf-8"))
            return await self._reconcile(uf, payload, polled_at, changed_upstream=False)

        if result.status != 200 or result.content is None:
            log.warning("EA16 %s status=%s", uf, result.status)
            await self.db.upsert_ea16_state(
                uf,
                etag=(state or {}).get("etag") if state else None,
                last_modified=(state or {}).get("last_modified") if state else None,
                polled_at=polled_at,
            )
            return 0

        raw_path.write_bytes(result.content)
        payload = json.loads(result.content.decode("utf-8"))
        await self.db.upsert_ea16_state(
            uf,
            etag=result.etag,
            last_modified=result.last_modified,
            polled_at=polled_at,
        )
        return await self._reconcile(uf, payload, polled_at, changed_upstream=True)

    async def _reconcile(
        self, uf: str, payload: dict, polled_at: str, *, changed_upstream: bool
    ) -> int:
        """Compare EA16 against DB state in memory, bulk-write, and enqueue work."""
        uf_u = uf.upper()
        prev_state = await self.db.get_uf_section_state(uf_u)
        completed = await self.db.get_uf_completed_sections(uf_u)

        rows: list[tuple] = []
        to_enqueue: list[SectionQueueItem] = []
        total = ready = skipped = 0

        for key, da, ha, principal in iter_sections_from_ea16(payload):
            key = SectionKey(uf_u, key.municipality_code, key.zone, key.section).padded()
            if not self.shard.owns(key):
                skipped += 1
                continue
            skey = (key.municipality_code, key.zone, key.section)
            total += 1
            is_ready = bool(da and ha)
            if is_ready:
                ready += 1

            prev = prev_state.get(skey)
            changed = prev is None or prev.get("da") != da or prev.get("ha") != ha

            if changed or changed_upstream:
                rows.append(
                    (uf_u, *skey, da, ha, principal, polled_at, bool(changed and prev is not None))
                )

            if not is_ready or key in self.inflight:
                continue

            if changed:
                enqueue = True  # new section or new da/ha (possible retransmission)
            elif skey in completed:
                enqueue = False
            else:
                attempts = int((prev or {}).get("fetch_attempts") or 0)
                enqueue = attempts < MAX_FETCH_ATTEMPTS and _older_than(
                    (prev or {}).get("fetch_last_at"), RETRY_AFTER_S
                )

            if enqueue:
                to_enqueue.append(
                    SectionQueueItem(
                        key=key,
                        tse_avail_da=da,
                        tse_avail_ha=ha,
                        local_discovery_time=polled_at,
                        principal_section=principal,
                    )
                )

        await self.db.bulk_upsert_section_seen(rows)

        for item in to_enqueue:
            self.inflight.add(item.key)
            await self.queue.put(item)

        if self.shard.n > 1:
            log.info(
                "EA16 %s: sections=%d ready=%d done=%d enqueued=%d other_shards=%d",
                uf_u,
                total,
                ready,
                len(completed),
                len(to_enqueue),
                skipped,
            )
        else:
            log.info(
                "EA16 %s: sections=%d ready=%d done=%d enqueued=%d",
                uf_u,
                total,
                ready,
                len(completed),
                len(to_enqueue),
            )
        return len(to_enqueue)

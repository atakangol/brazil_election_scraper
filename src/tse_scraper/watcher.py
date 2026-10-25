"""EA16 UF watcher: poll monitoring files and enqueue ready sections."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.http import RateLimitedClient
from tse_scraper.models import SectionKey, SectionQueueItem
from tse_scraper.sampler import ForeignSection, SamplePool
from tse_scraper.sharding import ShardFilter
from tse_scraper.workqueue import WorkQueues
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
# A saved section is looked at again after this, and only while the queue of
# new receipts is shallow. One request per section; a full national pass at
# 60 req/s is about two and a half hours.
RECHECK_AFTER_S = 30 * 60


@dataclass
class ListCheck:
    """What one state-list read found for this shard."""

    sections: int = 0
    ready: int = 0
    already_saved: int = 0
    need_download: int = 0
    no_receipt: int = 0  # ready, but TSE answered 404 (e.g. aggregated section)
    enqueued: int = 0
    list_changed: bool = False
    ok: bool = True

    def add(self, other: ListCheck) -> None:
        self.sections += other.sections
        self.ready += other.ready
        self.already_saved += other.already_saved
        self.need_download += other.need_download
        self.no_receipt += other.no_receipt
        self.enqueued += other.enqueued
        self.list_changed = self.list_changed or other.list_changed
        self.ok = self.ok and other.ok


def _older_than(iso: str | None, seconds: float) -> bool:
    then = parse_iso(iso)
    if then is None:
        return True
    return (datetime.now(timezone.utc) - then).total_seconds() >= seconds


def _recheck_sort_key(iso: str | None) -> str:
    """Oldest first. A section that has never been fetched sorts first."""
    then = parse_iso(iso)
    if then is None:
        return ""
    return then.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


class Ea16Watcher:
    def __init__(
        self,
        settings: Settings,
        client: RateLimitedClient,
        db: Database,
        queue: asyncio.Queue[SectionQueueItem | None] | WorkQueues,
        inflight: set[SectionKey] | None = None,
        sample_pool: SamplePool | None = None,
    ) -> None:
        self.settings = settings
        self.client = client
        self.db = db
        self.queue = queue
        self.inflight = inflight if inflight is not None else set()
        self.sample_pool = sample_pool
        self.shard: ShardFilter = settings.shard_filter
        self._stop = asyncio.Event()
        # (sort key, item) for saved sections due another look this cycle.
        self._recheck_due: list[tuple[str, SectionQueueItem]] = []

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        while not self._stop.is_set():
            cycle_start = utc_now_iso()
            self._recheck_due = []
            log.info("Checking the list for shard %s", self.shard.spec)
            total = ListCheck()
            for uf in self.settings.ufs:
                if self._stop.is_set():
                    break
                try:
                    total.add(await self._poll_uf(uf))
                except Exception:
                    total.ok = False
                    log.exception("Could not check the state list for %s", uf)
            await self.db.set_meta("last_ea16_cycle_at", cycle_start)
            log.info("%s", _cycle_message(total))
            if total.sections:
                log.info("%s", _progress_message(total, self.shard.spec))
            if self.sample_pool is not None and self.sample_pool.ready_count:
                ready, taken = self.sample_pool.stats()
                log.info(
                    "Outside this shard: %s ready ballots, %s already sampled.",
                    f"{ready:,}",
                    f"{taken:,}",
                )
            if not self._stop.is_set():
                await self._fill_recheck_pass()
            else:
                self._recheck_due.clear()
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.ea16_interval_s
                )
            except asyncio.TimeoutError:
                pass

    async def _poll_uf(self, uf: str) -> ListCheck:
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
                return ListCheck()
            payload = json.loads(raw_path.read_bytes().decode("utf-8"))
            return await self._reconcile(uf, payload, polled_at, changed_upstream=False)

        if result.status != 200 or result.content is None:
            detail = f" — {result.error}" if result.error else ""
            status = f"HTTP {result.status}" if result.status else "no response"
            log.warning(
                "Could not read the state list for %s: %s %s%s",
                uf,
                status,
                url,
                detail,
            )
            await self.db.upsert_ea16_state(
                uf,
                etag=(state or {}).get("etag") if state else None,
                last_modified=(state or {}).get("last_modified") if state else None,
                polled_at=polled_at,
            )
            return ListCheck(ok=False)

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
    ) -> ListCheck:
        """Compare EA16 against DB state in memory, bulk-write, and enqueue work."""
        uf_u = uf.upper()
        prev_state = await self.db.get_uf_section_state(uf_u)
        completed = await self.db.get_uf_completed_sections(uf_u)

        rows: list[tuple] = []
        to_enqueue: list[SectionQueueItem] = []
        foreign: list[ForeignSection] = []
        total = ready = already_saved = need_download = no_receipt = skipped = 0

        for key, da, ha, principal in iter_sections_from_ea16(payload):
            key = SectionKey(uf_u, key.municipality_code, key.zone, key.section).padded()
            if not self.shard.owns(key):
                skipped += 1
                if self.sample_pool is not None and da and ha:
                    foreign.append(
                        ForeignSection(
                            key=key,
                            da=da,
                            ha=ha,
                            principal=principal,
                            discovered_at=polled_at,
                        )
                    )
                continue
            skey = (key.municipality_code, key.zone, key.section)
            total += 1
            is_ready = bool(da and ha)
            prev = prev_state.get(skey)
            if is_ready:
                ready += 1
                if skey in completed:
                    already_saved += 1
                else:
                    need_download += 1
                    if (prev or {}).get("fetch_status") == 404:
                        no_receipt += 1

            changed = prev is None or prev.get("da") != da or prev.get("ha") != ha

            if changed or changed_upstream:
                rows.append(
                    (uf_u, *skey, da, ha, principal, polled_at, bool(changed and prev is not None))
                )

            # A download already in flight is left alone, unless da/ha just
            # changed: that is TSE's retransmission signal and must not wait
            # behind a revision-pass item sitting in inflight.
            if not is_ready or (key in self.inflight and not changed):
                continue

            if changed:
                enqueue = True  # new section or new da/ha (possible retransmission)
            elif skey in completed:
                enqueue = False
                last = (prev or {}).get("fetch_last_at")
                last_s = last if isinstance(last, str) else None
                if _older_than(last_s, RECHECK_AFTER_S):
                    self._recheck_due.append(
                        (
                            _recheck_sort_key(last_s),
                            SectionQueueItem(
                                key=key,
                                tse_avail_da=da,
                                tse_avail_ha=ha,
                                local_discovery_time=polled_at,
                                principal_section=principal,
                                recheck=True,
                            ),
                        )
                    )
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
        if self.sample_pool is not None:
            self.sample_pool.replace_uf(uf_u, foreign)

        for item in to_enqueue:
            self.inflight.add(item.key)
            await self.queue.put(item)

        if skipped and self.shard.n > 1:
            log.debug(
                "%s: %d sections belong to other shards",
                uf_u,
                skipped,
            )
        return ListCheck(
            sections=total,
            ready=ready,
            already_saved=already_saved,
            need_download=need_download,
            no_receipt=no_receipt,
            enqueued=len(to_enqueue),
            list_changed=changed_upstream,
        )

    def _recheck_batch(self) -> int:
        """About one cycle of requests, so a pass walks forward without a huge queue."""
        rate = self.settings.effective_rps
        client = self.client
        if client is not None:
            rate = min(rate, float(client.current_rate_limit))
        return max(self.settings.workers, int(rate * self.settings.ea16_interval_s))

    async def _fill_recheck_pass(self) -> int:
        """Queue the oldest saved sections for another EA18 look.

        New receipts stay on the owned lane and are always taken first. This
        lane only fills while that backlog is shallow. The 8-attempt budget
        is not used here; the worker just records the time of the look.
        """
        due = self._recheck_due
        self._recheck_due = []
        queue = self.queue
        if not due or not isinstance(queue, WorkQueues):
            return 0
        if queue.owned_qsize() > self.settings.workers:
            log.info(
                "Revision pass waiting: %s saved sections are due, "
                "but %s receipts are still queued.",
                f"{len(due):,}",
                f"{queue.owned_qsize():,}",
            )
            return 0
        room = self._recheck_batch() - queue.recheck_qsize()
        if room <= 0:
            return 0
        due.sort(key=lambda pair: pair[0])
        chosen = due[:room]
        for _, item in chosen:
            self.inflight.add(item.key)
            queue.put_recheck_nowait(item)
        log.info(
            "Revision pass: checking %s saved sections for a new file. %s more are due.",
            f"{len(chosen):,}",
            f"{len(due) - len(chosen):,}",
        )
        return len(chosen)


def _pct(part: int, whole: int) -> str:
    return f"{100.0 * part / whole:.1f}%" if whole else "-"


def _progress_message(total: ListCheck, shard_spec: str) -> str:
    """One-line shard progress, e.g. for 'how far are we' at a glance."""
    line = (
        f"Shard {shard_spec} progress: {total.sections:,} sections. "
        f"Opened by TSE: {total.ready:,} ({_pct(total.ready, total.sections)}). "
        f"Saved: {total.already_saved:,} "
        f"({_pct(total.already_saved, total.sections)} of all, "
        f"{_pct(total.already_saved, total.ready)} of opened)."
    )
    if total.no_receipt:
        line += f" {total.no_receipt:,} opened sections have no receipt on TSE (404)."
    return line


def _cycle_message(total: ListCheck) -> str:
    if not total.ok and total.sections == 0:
        return "Could not read the list this minute."
    head = "List updated." if total.list_changed else "List unchanged."
    need = total.need_download
    ready = total.ready
    noun = "receipt" if need == 1 else "receipts"
    if ready == 0:
        return f"{head} 0 receipts need downloading. No section on this shard is ready yet."
    if need == 0:
        ready_noun = "section" if ready == 1 else "sections"
        return (
            f"{head} 0 receipts need downloading. "
            f"All {ready:,} ready {ready_noun} on this shard are saved."
        )
    line = (
        f"{head} {need:,} {noun} need downloading "
        f"({total.already_saved:,} already saved of {ready:,} ready on this shard)."
    )
    if total.enqueued:
        line += f" Added {total.enqueued:,} to the queue this minute."
    return line

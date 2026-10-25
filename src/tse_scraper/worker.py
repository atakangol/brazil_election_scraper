"""Download workers: EA18 metadata → BU binary → parse → store."""

from __future__ import annotations

import json
import logging

from tse_scraper.bu_parser import parse_bu_bytes
from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.http import RateLimitedClient
from tse_scraper.models import SectionQueueItem
from tse_scraper.sampler import SamplePool
from tse_scraper.timeutil import utc_now_iso
from tse_scraper.urls import bu_url, ea18_url
from tse_scraper.workqueue import WorkQueues

log = logging.getLogger(__name__)


def _pick_bu_filename(arq_list: list) -> str | None:
    """Prefer explicit BU type; fall back to .bu / -bu.dat name."""
    if not arq_list:
        return None
    for item in arq_list:
        if not isinstance(item, dict):
            continue
        tp = str(item.get("tp") or item.get("tipo") or "").lower()
        nm = item.get("nm") or item.get("nome") or item.get("n")
        if nm and tp in ("bu", "busa", "boletim"):
            return str(nm)
    for item in arq_list:
        if not isinstance(item, dict):
            continue
        nm = item.get("nm") or item.get("nome") or item.get("n")
        if not nm:
            continue
        lower = str(nm).lower()
        if lower.endswith(".bu") or lower.endswith(".busa") or lower.endswith("-bu.dat"):
            return str(nm)
    return None


def _filenames_payload(arq_list: list) -> dict:
    out: dict[str, list[str]] = {}
    for item in arq_list or []:
        if not isinstance(item, dict):
            continue
        tp = str(item.get("tp") or item.get("tipo") or "other")
        nm = item.get("nm") or item.get("nome") or item.get("n")
        if not nm:
            continue
        out.setdefault(tp, []).append(str(nm))
    return out


class DownloadWorker:
    def __init__(
        self,
        worker_id: int,
        settings: Settings,
        client: RateLimitedClient,
        db: Database,
        queue: WorkQueues,
        inflight: set | None = None,
        sample_pool: SamplePool | None = None,
    ) -> None:
        self.worker_id = worker_id
        self.settings = settings
        self.client = client
        self.db = db
        self.queue = queue
        self.inflight = inflight if inflight is not None else set()
        self.sample_pool = sample_pool

    async def run(self) -> None:
        log.debug("Worker %d started", self.worker_id)
        while True:
            item, source = await self.queue.get()
            try:
                if item is None:
                    return
                await self._process(item)
            except Exception:
                if item is not None and item.sampled:
                    self._cooldown_sample(item, 120)
                label = _section_label(item.key) if item is not None else "?"
                log.exception("Download failed for %s", label)
            finally:
                if item is not None:
                    self.inflight.discard(item.key)
                self.queue.task_done(source)

    async def _process(self, item: SectionQueueItem) -> None:
        key = item.key.padded()
        if item.recheck:
            # Stamp before the request. A failure still waits out the cooldown,
            # and the attempt counter is left untouched.
            await self.db.note_recheck(
                key.uf,
                key.municipality_code,
                key.zone,
                key.section,
                utc_now_iso(),
            )
        url = ea18_url(
            self.settings,
            key.uf,
            key.municipality_code,
            key.zone,
            key.section,
        )
        result = await self.client.get(url)
        downloaded_at = utc_now_iso()
        label = _section_label(key)
        if result.transient:
            log.warning(
                "Could not download the receipt for %s: %s %s%s. %s",
                label,
                _status_text(result.status),
                result.url,
                _error_suffix(result.error),
                _retry_clause(item),
            )
            await self._finish_sample(item, cooldown_s=120)
            return
        if not item.sampled and not item.recheck:
            await self.db.mark_fetch_attempt(
                key.uf, key.municipality_code, key.zone, key.section, result.status, downloaded_at
            )
        if result.status != 200 or result.content is None:
            # 404 = not published (e.g. aggregated section); others are retried
            # by the watcher on a later cycle.
            if result.status == 404:
                log.warning(
                    "Receipt was not published for %s: HTTP 404 %s",
                    label,
                    result.url,
                )
                await self._finish_sample(item, outcome="missing")
            else:
                log.warning(
                    "Could not download the receipt for %s: %s %s%s. %s",
                    label,
                    _status_text(result.status),
                    result.url,
                    _error_suffix(result.error),
                    _retry_clause(item),
                )
                await self._finish_sample(item, cooldown_s=300)
            return

        ea18_path = (
            self.settings.raw_dir
            / "ea18"
            / key.uf.lower()
            / key.municipality_code
            / key.zone
            / f"{key.section}.json"
        )
        ea18_path.parent.mkdir(parents=True, exist_ok=True)
        ea18_path.write_bytes(result.content)

        payload = json.loads(result.content.decode("utf-8"))
        hashes = payload.get("hashes") or []
        if not hashes:
            log.warning(
                "Receipt for %s has no file hash, so there is nothing to download. %s",
                label,
                url,
            )
            await self._finish_sample(item, outcome="missing")
            return

        saved = False
        retry = False
        had_filename = False
        for idx, h in enumerate(hashes):
            if not isinstance(h, dict):
                continue
            bu_hash = h.get("hash") or h.get("h")
            if not bu_hash:
                continue
            bu_hash = str(bu_hash)
            arq = h.get("arq") or h.get("nmarq") or []
            # nmarq may be a flat list of filenames (2022-style)
            if arq and isinstance(arq[0], str):
                arq = [{"nm": name, "tp": _guess_tp(name)} for name in arq]

            bu_filename = _pick_bu_filename(arq if isinstance(arq, list) else [])
            filenames = _filenames_payload(arq if isinstance(arq, list) else [])
            dr = h.get("dr")
            hr = h.get("hr")

            await self.db.upsert_ea18_hash(
                {
                    "uf": key.uf,
                    "municipality_code": key.municipality_code,
                    "zone": key.zone,
                    "section": key.section,
                    "bu_hash": bu_hash,
                    "ea16_da": item.tse_avail_da,
                    "ea16_ha": item.tse_avail_ha,
                    "dr": dr,
                    "hr": hr,
                    "hash_status": h.get("st"),
                    "hash_index": idx,
                    "filenames_json": json.dumps(filenames, ensure_ascii=False),
                    "bu_filename": bu_filename,
                    "ea18_source_url": url,
                    "ea18_downloaded_at": downloaded_at,
                    "local_discovery_time": item.local_discovery_time,
                    "role": "sample" if item.sampled else "owned",
                }
            )

            if not bu_filename:
                continue
            had_filename = True
            if await self.db.has_bu_result(
                key.uf,
                key.municipality_code,
                key.zone,
                key.section,
                bu_hash,
            ):
                saved = True
                continue

            outcome = await self._download_bu(
                key=key,
                bu_hash=bu_hash,
                bu_filename=bu_filename,
                dr=dr,
                hr=hr,
                item=item,
            )
            if outcome == "saved":
                saved = True
            elif outcome == "transient":
                retry = True

        if saved and not retry:
            await self._finish_sample(item, outcome="saved")
        elif retry:
            await self._finish_sample(item, cooldown_s=120)
        elif not had_filename:
            await self._finish_sample(item, outcome="missing")
        else:
            await self._finish_sample(item, cooldown_s=300)

    async def _download_bu(
        self,
        *,
        key,
        bu_hash: str,
        bu_filename: str,
        dr,
        hr,
        item: SectionQueueItem,
    ) -> str:
        url = bu_url(
            self.settings,
            key.uf,
            key.municipality_code,
            key.zone,
            key.section,
            bu_hash,
            bu_filename,
        )
        result = await self.client.get(url)
        local_download_time = utc_now_iso()
        label = _section_label(key)
        if result.transient:
            log.warning(
                "Could not download the ballot for %s: %s %s%s. %s",
                label,
                _status_text(result.status),
                result.url,
                _error_suffix(result.error),
                _retry_clause(item),
            )
            if not item.sampled and not item.recheck:
                await self.db.release_fetch_attempt(
                    key.uf, key.municipality_code, key.zone, key.section
                )
            return "transient"
        if result.status != 200 or result.content is None:
            log.warning(
                "Could not download the ballot for %s: %s %s%s",
                label,
                _status_text(result.status),
                result.url,
                _error_suffix(result.error),
            )
            await self.db.upsert_bu_result(
                {
                    "uf": key.uf,
                    "municipality_code": key.municipality_code,
                    "zone": key.zone,
                    "section": key.section,
                    "bu_hash": bu_hash,
                    "tse_avail_time": _combine_da_ha(
                        item.tse_avail_da, item.tse_avail_ha
                    ),
                    "tse_receipt_time": _combine_da_ha(dr, hr),
                    "local_discovery_time": item.local_discovery_time,
                    "local_download_time": local_download_time,
                    "votes_json": None,
                    "votes_blank": None,
                    "votes_null": None,
                    "total_registered": None,
                    "bu_path": None,
                    "parse_error": f"HTTP {result.status}",
                    "role": "sample" if item.sampled else "owned",
                }
            )
            return "failed"

        bu_path = (
            self.settings.raw_dir
            / "bu"
            / key.uf.lower()
            / key.municipality_code
            / key.zone
            / key.section
            / bu_hash
            / bu_filename
        )
        bu_path.parent.mkdir(parents=True, exist_ok=True)
        bu_path.write_bytes(result.content)

        parse_error = None
        votes_json = None
        blank = null = registered = None
        try:
            votes = parse_bu_bytes(result.content, self.settings.asn1_path)
            votes_json = votes.raw_summary or {
                "candidates": votes.candidates,
                "blank": votes.blank,
                "null": votes.null,
                "total_registered": votes.total_registered,
            }
            blank = votes.blank
            null = votes.null
            registered = votes.total_registered
        except Exception as exc:
            parse_error = str(exc)
            log.warning(
                "Downloaded the ballot for %s but could not read the votes (hash %s): %s",
                label,
                bu_hash,
                exc,
                exc_info=True,
            )

        await self.db.upsert_bu_result(
            {
                "uf": key.uf,
                "municipality_code": key.municipality_code,
                "zone": key.zone,
                "section": key.section,
                "bu_hash": bu_hash,
                "tse_avail_time": _combine_da_ha(
                    item.tse_avail_da, item.tse_avail_ha
                ),
                "tse_receipt_time": _combine_da_ha(dr, hr),
                "local_discovery_time": item.local_discovery_time,
                "local_download_time": local_download_time,
                "votes_json": votes_json,
                "votes_blank": blank,
                "votes_null": null,
                "total_registered": registered,
                "bu_path": str(bu_path),
                "parse_error": parse_error,
                "role": "sample" if item.sampled else "owned",
            }
        )
        if parse_error is None:
            if item.recheck:
                log.info("New hash for %s", label)
            else:
                kind = "sample " if item.sampled else ""
                log.info("Downloaded %s%s", kind, label)
        return "saved"

    async def _finish_sample(
        self,
        item: SectionQueueItem,
        outcome: str | None = None,
        cooldown_s: float | None = None,
    ) -> None:
        if not item.sampled:
            return
        key = item.key.padded()
        if outcome is not None and item.tse_avail_da and item.tse_avail_ha:
            await self.db.mark_sample_done(
                key.uf,
                key.municipality_code,
                key.zone,
                key.section,
                item.tse_avail_da,
                item.tse_avail_ha,
                outcome,
            )
            if self.sample_pool is not None:
                self.sample_pool.mark_settled(key, item.tse_avail_da, item.tse_avail_ha)
        elif cooldown_s is not None:
            self._cooldown_sample(item, cooldown_s)

    def _cooldown_sample(self, item: SectionQueueItem, seconds: float) -> None:
        if item.sampled and self.sample_pool is not None:
            self.sample_pool.mark_cooldown(item.key, seconds)


def _section_label(key) -> str:
    return f"{key.uf} {key.municipality_code}-{key.zone}-{key.section}"


def _status_text(status: int) -> str:
    return f"HTTP {status}" if status else "no response"


def _error_suffix(error: str | None) -> str:
    return f" — {error}" if error else ""


def _retry_clause(item: SectionQueueItem) -> str:
    if item.recheck:
        return "It will be looked at again later."
    return "Will try again on the next list check."


def _guess_tp(name: str) -> str:
    lower = name.lower()
    if lower.endswith(".bu") or lower.endswith(".busa") or "bu.dat" in lower:
        return "bu"
    if "rdv" in lower:
        return "rdv"
    if "log" in lower:
        return "logjez"
    if "imgbu" in lower:
        return "imgbu"
    if "vscmr" in lower:
        return "vscmr"
    return "other"


def _combine_da_ha(d: str | None, h: str | None) -> str | None:
    if d and h:
        return f"{d} {h}"
    return d or h

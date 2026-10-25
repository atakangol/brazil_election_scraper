"""Download workers: EA18 metadata → BU binary → parse → store."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from tse_scraper.bu_parser import parse_bu_bytes
from tse_scraper.config import Settings
from tse_scraper.db import Database
from tse_scraper.http import RateLimitedClient
from tse_scraper.models import SectionQueueItem
from tse_scraper.timeutil import utc_now_iso
from tse_scraper.urls import bu_url, ea18_url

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
        queue: asyncio.Queue[SectionQueueItem | None],
        inflight: set | None = None,
    ) -> None:
        self.worker_id = worker_id
        self.settings = settings
        self.client = client
        self.db = db
        self.queue = queue
        self.inflight = inflight if inflight is not None else set()

    async def run(self) -> None:
        log.debug("Worker %d started", self.worker_id)
        while True:
            item = await self.queue.get()
            try:
                if item is None:
                    return
                await self._process(item)
            except Exception:
                label = _section_label(item.key) if item is not None else "?"
                log.exception("Download failed for %s", label)
            finally:
                if item is not None:
                    self.inflight.discard(item.key)
                self.queue.task_done()

    async def _process(self, item: SectionQueueItem) -> None:
        key = item.key.padded()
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
                "Could not download the receipt for %s: %s %s%s. Will try again on the next list check.",
                label,
                _status_text(result.status),
                result.url,
                _error_suffix(result.error),
            )
            return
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
            else:
                log.warning(
                    "Could not download the receipt for %s: %s %s%s. Will try again on the next list check.",
                    label,
                    _status_text(result.status),
                    result.url,
                    _error_suffix(result.error),
                )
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
            return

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
                }
            )

            if not bu_filename:
                continue
            if await self.db.has_bu_result(
                key.uf,
                key.municipality_code,
                key.zone,
                key.section,
                bu_hash,
            ):
                continue

            await self._download_bu(
                key=key,
                bu_hash=bu_hash,
                bu_filename=bu_filename,
                dr=dr,
                hr=hr,
                item=item,
            )

    async def _download_bu(
        self,
        *,
        key,
        bu_hash: str,
        bu_filename: str,
        dr,
        hr,
        item: SectionQueueItem,
    ) -> None:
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
                "Could not download the ballot for %s: %s %s%s. Will try again on the next list check.",
                label,
                _status_text(result.status),
                result.url,
                _error_suffix(result.error),
            )
            await self.db.release_fetch_attempt(
                key.uf, key.municipality_code, key.zone, key.section
            )
            return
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
                }
            )
            return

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
            }
        )
        if parse_error is None:
            log.info("Downloaded %s", label)


def _section_label(key) -> str:
    return f"{key.uf} {key.municipality_code}-{key.zone}-{key.section}"


def _status_text(status: int) -> str:
    return f"HTTP {status}" if status else "no response"


def _error_suffix(error: str | None) -> str:
    return f" — {error}" if error else ""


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

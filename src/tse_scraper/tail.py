"""One machine picks up the night without opening the other machines' zips.

The other runs are assumed already stopped. This process does not read their
folders or zip files. It downloads sections TSE marked ready at or after
10 minutes before this start, then keeps polling so later sections come here
too. A restart of the same folder keeps that same start time.

Run:

    python -m tse_scraper.tail
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tse_scraper.app import StartupError, run_collector
from tse_scraper.cli import _choose_data_dir, _setup_logging, _zip_after_stop
from tse_scraper.config import Settings, parse_uf_list
from tse_scraper.db import Database
from tse_scraper.timeutil import parse_iso, utc_now_iso
from tse_scraper.watcher import (
    Ea16Watcher,
    ListCheck,
    _cycle_message,
    _progress_message,
)

log = logging.getLogger(__name__)

# Brazil has no daylight saving. TSE stamps da/ha in this clock.
BRASILIA = timezone(timedelta(hours=-3))
# Operators in this project read Turkey time. Turkey is fixed UTC+3.
TURKEY = timezone(timedelta(hours=3))

TAIL_SINCE_META = "tail_since"
DEFAULT_MINUTES_BEFORE = 10

# Set by main() before the collector builds a watcher. The collector calls
# the watcher with the usual arguments, so the cutoff travels this way
# instead of through the existing run command.
_ACTIVE_CUTOFF: datetime | None = None


def clock_label(moment: datetime) -> str:
    """Wall time on the receipt stamp, with Turkey time beside it."""
    brasilia = moment.astimezone(BRASILIA)
    turkey = moment.astimezone(TURKEY)
    return f"{brasilia:%Y-%m-%d %H:%M:%S} Brasília ({turkey:%H:%M:%S} Turkey)"


def cutoff_from_now(minutes_before: int, now: datetime | None = None) -> datetime:
    """Inclusive start of the window: this many minutes before ``now``."""
    if minutes_before < 0:
        raise ValueError("minutes_before cannot be negative")
    current = now or datetime.now(BRASILIA)
    if current.tzinfo is None:
        current = current.replace(tzinfo=BRASILIA)
    else:
        current = current.astimezone(BRASILIA)
    return current - timedelta(minutes=minutes_before)


def parse_da_ha(da: str, ha: str) -> datetime | None:
    """TSE availability stamp. ``da`` is dd/mm/yyyy, ``ha`` is hh:mm:ss, Brasília."""
    try:
        parsed = datetime.strptime(f"{da.strip()} {ha.strip()}", "%d/%m/%Y %H:%M:%S")
    except (ValueError, AttributeError):
        return None
    return parsed.replace(tzinfo=BRASILIA)


def _blank(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def filter_ready_before(payload: dict, cutoff: datetime) -> tuple[dict, int]:
    """Copy an EA16 file without sections whose ready-time is before ``cutoff``.

    A section with no ready-time stays, so a later stamp can still be seen.
    A stamp that cannot be read stays too, and is downloaded rather than dropped.
    ``cutoff`` itself is kept.
    """
    skipped = 0
    states = []
    for state in payload.get("abr") or []:
        municipalities = []
        for municipality in state.get("mu") or []:
            zone_key = "zon" if "zon" in municipality else "z" if "z" in municipality else None
            if zone_key is None:
                municipalities.append(municipality)
                continue
            zones = []
            for zone in municipality.get(zone_key) or []:
                section_key = "sec" if "sec" in zone else "s" if "s" in zone else None
                if section_key is None:
                    zones.append(zone)
                    continue
                kept = []
                for section in zone.get(section_key) or []:
                    da = _blank(section.get("da"))
                    ha = _blank(section.get("ha"))
                    if da and ha:
                        stamp = parse_da_ha(da, ha)
                        if stamp is not None and stamp < cutoff:
                            skipped += 1
                            continue
                    kept.append(section)
                zone_copy = dict(zone)
                zone_copy[section_key] = kept
                zones.append(zone_copy)
            municipality_copy = dict(municipality)
            municipality_copy[zone_key] = zones
            municipalities.append(municipality_copy)
        state_copy = dict(state)
        state_copy["mu"] = municipalities
        states.append(state_copy)
    copied = dict(payload)
    copied["abr"] = states
    return copied, skipped


class TailWatcher(Ea16Watcher):
    """The ordinary list check, limited to sections ready at the cutoff or later."""

    def __init__(
        self,
        settings,
        client,
        db,
        queue,
        inflight=None,
        sample_pool=None,
        *,
        cutoff: datetime | None = None,
    ) -> None:
        super().__init__(settings, client, db, queue, inflight, sample_pool)
        chosen = cutoff if cutoff is not None else _ACTIVE_CUTOFF
        if chosen is None:
            raise RuntimeError("tail cutoff is not set")
        self.cutoff = chosen
        self.left_earlier = 0

    @property
    def since_label(self) -> str:
        return clock_label(self.cutoff)

    async def run(self) -> None:
        await self.db.set_meta(
            TAIL_SINCE_META, self.cutoff.isoformat(timespec="milliseconds")
        )
        log.info(
            "Polling sections TSE marked ready at or after %s, and anything later.",
            self.since_label,
        )
        while not self._stop.is_set():
            cycle_start = utc_now_iso()
            self._recheck_due = []
            self.left_earlier = 0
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
            _log_cycle(total, self.left_earlier, self.since_label)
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

    async def _reconcile(
        self, uf: str, payload: dict, polled_at: str, *, changed_upstream: bool
    ) -> ListCheck:
        kept, skipped = filter_ready_before(payload, self.cutoff)
        self.left_earlier += skipped
        return await super()._reconcile(
            uf, kept, polled_at, changed_upstream=changed_upstream
        )


def _log_cycle(total: ListCheck, earlier: int, since_label: str) -> None:
    if not total.ok and total.sections == 0:
        log.info("%s", _cycle_message(total))
        return
    if earlier and total.ready == 0 and total.need_download == 0:
        head = "List updated." if total.list_changed else "List unchanged."
        log.info(
            "%s 0 receipts need downloading. "
            "%s sections were already ready before %s and stay with the other machines.",
            head,
            f"{earlier:,}",
            since_label,
        )
        return
    log.info("%s", _cycle_message(total))
    if earlier:
        log.info(
            "%s sections were already ready before %s and stay with the other machines.",
            f"{earlier:,}",
            since_label,
        )


async def stored_cutoff(data_dir: Path) -> datetime | None:
    """Cutoff written by an earlier tail run in this folder, if there is one."""
    db_path = data_dir / "archive.sqlite3"
    if not db_path.is_file():
        return None
    db = Database(db_path)
    await db.connect()
    try:
        return parse_iso(await db.get_meta(TAIL_SINCE_META))
    finally:
        await db.close()


def _print_banner(cutoff: datetime, *, continued: bool) -> None:
    print("This runs on this one machine.")
    print("The other runs are assumed finished. Their zip files are not opened.")
    if continued:
        print("This folder already has a start time. Polling continues from")
    else:
        print("Downloading sections TSE marked ready at or after")
    print(f"  {clock_label(cutoff)}")
    print("Anything that becomes ready after that is downloaded here too.")
    print("Polling keeps going until you stop it with Ctrl+C.")
    print()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tse_scraper.tail",
        description=(
            "Poll every section on this one machine, from 10 minutes before "
            "this start, and keep polling. Does not open other machines' zip files."
        ),
    )
    parser.add_argument(
        "--round",
        type=int,
        choices=(1, 2),
        default=2,
        help="Election round (default: 2)",
    )
    parser.add_argument("--pleito", type=int, default=None, help="Override pleito code")
    parser.add_argument("--election", type=int, default=None, help="Override election code")
    parser.add_argument("--cycle", type=str, default=None, help="Override cycle (ele2026)")
    parser.add_argument(
        "--rate",
        "--max-rps",
        dest="max_rps",
        type=float,
        default=60.0,
        help="Requests/sec for this machine (default 60, hard cap 98)",
    )
    parser.add_argument(
        "--minutes-before",
        type=int,
        default=DEFAULT_MINUTES_BEFORE,
        help=(
            "Include sections TSE marked ready this many minutes before the start "
            f"(default {DEFAULT_MINUTES_BEFORE}). "
            "Ignored when this folder already stored a start time."
        ),
    )
    parser.add_argument(
        "--node-id",
        type=str,
        default=None,
        help="Node identifier stored on rows (default: hostname, or tail)",
    )
    parser.add_argument("--workers", type=int, default=32, help="Download worker count")
    parser.add_argument(
        "--uf",
        type=str,
        default=None,
        help="Comma-separated UF filter (e.g. AC,SP,ZZ)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Where this machine's archive goes (default: data_r<round>_tail)",
    )
    parser.add_argument(
        "--ea16-interval",
        type=float,
        default=60.0,
        help="Seconds between list polls",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Use a data folder whose stored layout does not match this run",
    )
    parser.add_argument(
        "--no-ele-c",
        action="store_true",
        help="Skip refreshing codes from ele-c.json",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Do not prompt; accept the default data folder",
    )
    parser.add_argument(
        "--no-zip",
        action="store_true",
        help="Do not zip this machine's folder when the run stops",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    global _ACTIVE_CUTOFF

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.minutes_before < 0:
        parser.error("--minutes-before cannot be negative")
    _setup_logging(args.verbose)
    try:
        ufs = parse_uf_list(args.uf)
    except ValueError as exc:
        parser.error(str(exc))

    data_dir = _choose_data_dir(
        args.data_dir,
        Path(f"data_r{args.round}_tail"),
        assume_yes=args.yes,
    )
    if data_dir is None:
        return 1

    continued_cutoff = asyncio.run(stored_cutoff(data_dir))
    if continued_cutoff is not None:
        cutoff = continued_cutoff
        continued = True
    else:
        cutoff = cutoff_from_now(args.minutes_before)
        continued = False
    _print_banner(cutoff, continued=continued)

    node_id = (args.node_id or socket.gethostname() or "tail").strip()
    settings = Settings.for_round(
        args.round,
        max_rps=args.max_rps,
        ea16_interval_s=args.ea16_interval,
        workers=args.workers,
        ufs=ufs,
        data_dir=data_dir,
        pleito=args.pleito,
        election=args.election,
        cycle=args.cycle,
        shard_ids=frozenset({0}),
        n_shards=1,
        node_id=node_id,
        sample_outside=False,
    )

    import tse_scraper.app as app_module

    _ACTIVE_CUTOFF = cutoff
    app_module.Ea16Watcher = TailWatcher
    interrupted = False
    try:
        asyncio.run(
            run_collector(
                settings,
                refresh_ele_c=not args.no_ele_c,
                force=args.force,
            )
        )
    except StartupError as exc:
        logging.getLogger(__name__).error("%s", exc)
        return 2
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Interrupted")
        interrupted = True
    if not args.no_zip:
        _zip_after_stop(data_dir)
    return 130 if interrupted else 0


if __name__ == "__main__":
    sys.exit(main())

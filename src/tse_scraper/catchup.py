"""Continue a sharded election-night run on one machine.

After the rush, stop every shard process and copy each data folder here
(including ``archive.sqlite3-wal`` / ``-shm`` when they exist). ``import_catchup``
reads those databases, plus any ballot files that never made it into a
database, into one single-node archive. The collector then downloads only
sections that are still missing.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from tse_scraper.bu_parser import parse_bu_bytes
from tse_scraper.db import SEED_COLUMNS, Database
from tse_scraper.merge import resolve_db_inputs
from tse_scraper.pack import prepare_transfer_inputs
from tse_scraper.models import SectionKey
from tse_scraper.sharding import ShardFilter
from tse_scraper.timeutil import parse_iso, utc_now_iso
from tse_scraper.watcher import iter_sections_from_ea16

log = logging.getLogger(__name__)

LIVE_HEARTBEAT_S = 180.0
_FLUSH_EVERY = 200

# A section with no ``section_seen`` row is treated as new on the next list
# check and its receipt is downloaded again. File-only ballots therefore get
# a ``section_seen`` row from the newest saved EA16, with that list's da/ha,
# so an unchanged section stays queued-off.

_INSERT = {
    table: (
        f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join('?' for _ in cols)})"
    )
    for table, cols in SEED_COLUMNS.items()
}


class CatchupError(ValueError):
    """The catch-up folders cannot be used as given."""


@dataclass
class LiveNode:
    data_dir: Path
    node_id: str
    shards: str
    age_s: float


@dataclass
class CatchupReport:
    dest: Path
    sources: list[Path]
    saved_in_source: list[tuple[Path, int]]
    files_on_disk: int = 0
    files_adopted: int = 0
    files_unreadable: int = 0
    sections_done: int = 0
    ready_on_list: int | None = None
    still_missing: int | None = None
    lines: list[str] = field(default_factory=list)


def find_live_nodes(
    data_dirs: list[Path],
    *,
    max_age_s: float = LIVE_HEARTBEAT_S,
    now: datetime | None = None,
) -> list[LiveNode]:
    """Status files written in the last few minutes: that scraper may still be running."""
    now = now or datetime.now(timezone.utc)
    live: list[LiveNode] = []
    for data_dir in data_dirs:
        status_dir = data_dir / "status"
        if not status_dir.is_dir():
            continue
        for path in sorted(status_dir.glob("*.json")):
            age_s, node_id, shards = _heartbeat(path, now)
            if age_s <= max_age_s:
                live.append(
                    LiveNode(
                        data_dir=data_dir,
                        node_id=node_id,
                        shards=shards,
                        age_s=age_s,
                    )
                )
    return live


def _heartbeat(path: Path, now: datetime) -> tuple[float, str, str]:
    node_id = path.stem
    shards = ""
    try:
        age_s = now.timestamp() - path.stat().st_mtime
    except OSError:
        age_s = 0.0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return age_s, node_id, shards
    if isinstance(payload, dict):
        node_id = str(payload.get("node_id") or node_id)
        shards = str(payload.get("shards") or "")
        seen = parse_iso(payload.get("utc") if isinstance(payload.get("utc"), str) else None)
        if seen is not None:
            age_s = (now - seen).total_seconds()
    return age_s, node_id, shards


def _saved_section_count(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM ("
            " SELECT DISTINCT uf, municipality_code, zone, section"
            " FROM bu_results WHERE bu_path IS NOT NULL)"
        ).fetchone()
        return int(row[0] or 0)
    finally:
        conn.close()


def _source_node_id(db_path: Path) -> str:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='node_id'"
        ).fetchone()
        if row and row[0]:
            return str(row[0])
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return db_path.parent.name or db_path.stem


def _assert_separate(dest_dir: Path, db_paths: list[Path]) -> None:
    dest = dest_dir.resolve()
    for db in db_paths:
        src = db.parent.resolve()
        if _inside(dest, src) or _inside(src, dest):
            raise CatchupError(
                f"Catch-up folder {dest} must be separate from the machine folder {src}."
            )


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _latest_ea16(data_dirs: list[Path]) -> dict[str, Path]:
    latest: dict[str, Path] = {}
    for data_dir in data_dirs:
        ea16_dir = data_dir / "raw" / "ea16"
        if not ea16_dir.is_dir():
            continue
        for path in ea16_dir.glob("*.json"):
            uf = path.stem.upper()
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            prev = latest.get(uf)
            if prev is None or mtime > prev.stat().st_mtime:
                latest[uf] = path
    return latest


def _ready_index(
    ea16_files: dict[str, Path],
) -> dict[tuple[str, str, str, str], tuple[str, str, str | None]]:
    """Ready sections from the newest saved state list for each UF."""
    ready: dict[tuple[str, str, str, str], tuple[str, str, str | None]] = {}
    for uf, path in ea16_files.items():
        try:
            payload = json.loads(path.read_bytes().decode("utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("Could not read state list %s: %s", path, exc)
            continue
        for key, da, ha, principal in iter_sections_from_ea16(payload):
            if not (da and ha):
                continue
            padded = SectionKey(uf, key.municipality_code, key.zone, key.section).padded()
            ready[(padded.uf, padded.municipality_code, padded.zone, padded.section)] = (
                da,
                ha,
                principal,
            )
    return ready


def _is_ballot_name(name: str) -> bool:
    lower = name.lower()
    return "-bu." in lower or lower.endswith(".bu") or lower.endswith(".busa")


def _iter_ballots(data_dir: Path):
    root = data_dir / "raw" / "bu"
    if not root.is_dir():
        return
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not _is_ballot_name(name):
                continue
            path = Path(dirpath) / name
            try:
                rel = path.relative_to(root)
            except ValueError:
                continue
            if len(rel.parts) != 6:
                continue
            uf, muni, zone, section, bu_hash, _filename = rel.parts
            if not bu_hash:
                continue
            yield (
                uf.upper(),
                str(muni).zfill(5),
                str(zone).zfill(4),
                str(section).zfill(4),
                bu_hash,
                path,
            )


def _mtime_iso(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(
            timespec="milliseconds"
        )
    except OSError:
        return utc_now_iso()


def _combine(date: str | None, clock: str | None) -> str | None:
    if date and clock:
        return f"{date} {clock}"
    return date or clock


def _ea18_hash(data_dir: Path, uf: str, muni: str, zone: str, section: str, bu_hash: str):
    path = data_dir / "raw" / "ea18" / uf.lower() / muni / zone / f"{section}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return None
    for idx, item in enumerate(payload.get("hashes") or []):
        if not isinstance(item, dict):
            continue
        found = str(item.get("hash") or item.get("h") or "")
        if found == bu_hash:
            return idx, item
    return None


def _filenames_json(item: dict) -> str | None:
    arq = item.get("arq") or item.get("nmarq") or []
    if isinstance(arq, list):
        return json.dumps(arq, ensure_ascii=False)
    return None


async def import_catchup(
    dest_dir: Path,
    sources: list[str] | list[Path],
    *,
    node_id: str,
    asn1_path: Path,
    force: bool = False,
) -> CatchupReport:
    """Load every source folder into ``dest_dir`` and return how much is still open.

    Existing rows in the destination win. A destination that already belongs to
    a shard layout is refused, unless ``force`` is set.
    """
    db_paths = resolve_db_inputs(prepare_transfer_inputs([str(s) for s in sources]))
    if not db_paths:
        raise CatchupError("No machine folders were given.")
    dest_dir = Path(dest_dir)
    _assert_separate(dest_dir, db_paths)
    dest_dir.mkdir(parents=True, exist_ok=True)

    saved_in_source = [(path, _saved_section_count(path)) for path in db_paths]
    db = Database(dest_dir / "archive.sqlite3", node_id=node_id)
    await db.connect()
    try:
        mismatches = await db.check_shard_meta(ShardFilter(), node_id)
        if mismatches and not force:
            raise CatchupError(
                "This folder already belongs to a different run "
                f"({'; '.join(mismatches)}). Pick another --data-dir, "
                "or pass --force."
            )
        if mismatches:
            log.warning("Continuing despite stored layout: %s", "; ".join(mismatches))

        for path, _count in saved_in_source:
            counts = await db.seed_from(path, ShardFilter())
            log.info(
                "Read %s: %s",
                path,
                ", ".join(f"{table}={n}" for table, n in counts.items()),
            )

        ea16_files = _latest_ea16([p.parent for p in db_paths])
        ready = _ready_index(ea16_files)
        files_on_disk, files_adopted, files_unreadable = await _adopt_ballots(
            db,
            db_paths,
            asn1_path=asn1_path,
            ready=ready,
        )
        await db.set_meta("catchup_from", json.dumps([str(p) for p in db_paths]))
        await db.set_meta("catchup_at", utc_now_iso())

        done = await _done_sections(db)
        report = CatchupReport(
            dest=dest_dir / "archive.sqlite3",
            sources=db_paths,
            saved_in_source=saved_in_source,
            files_on_disk=files_on_disk,
            files_adopted=files_adopted,
            files_unreadable=files_unreadable,
            sections_done=len(done),
            ready_on_list=len(ready) if ea16_files else None,
            still_missing=(len(set(ready) - done) if ea16_files else None),
        )
        report.lines = format_report(report)
        return report
    finally:
        await db.close()


async def _done_sections(db: Database) -> set[tuple[str, str, str, str]]:
    cur = await db.db.execute(
        "SELECT DISTINCT uf, municipality_code, zone, section "
        "FROM bu_results WHERE bu_path IS NOT NULL"
    )
    return {(r[0], r[1], r[2], r[3]) for r in await cur.fetchall()}


async def _done_hashes(db: Database) -> set[tuple[str, str, str, str, str]]:
    cur = await db.db.execute(
        "SELECT uf, municipality_code, zone, section, bu_hash "
        "FROM bu_results WHERE bu_path IS NOT NULL"
    )
    return {(r[0], r[1], r[2], r[3], r[4]) for r in await cur.fetchall()}


async def _adopt_ballots(
    db: Database,
    db_paths: list[Path],
    *,
    asn1_path: Path,
    ready: dict[tuple[str, str, str, str], tuple[str, str, str | None]],
) -> tuple[int, int, int]:
    done = await _done_hashes(db)
    pending: dict[str, list[tuple]] = {table: [] for table in SEED_COLUMNS}
    seen_sections: set[tuple[str, str, str, str]] = set()
    files_on_disk = 0
    files_adopted = 0
    files_unreadable = 0
    spec_checked = False

    async def flush() -> None:
        for table, rows in pending.items():
            if not rows:
                continue
            await db.db.executemany(_INSERT[table], rows)
            rows.clear()
        await db.db.commit()

    for db_path in db_paths:
        data_dir = db_path.parent
        node = _source_node_id(db_path)
        walked = 0
        for uf, muni, zone, section, bu_hash, path in _iter_ballots(data_dir):
            files_on_disk += 1
            walked += 1
            if walked % 50000 == 0:
                log.info("Read %s ballot files in %s", walked, data_dir)
            identity = (uf, muni, zone, section, bu_hash)
            if identity in done:
                continue
            try:
                payload = path.read_bytes()
            except OSError as exc:
                log.warning("Could not read ballot %s: %s", path, exc)
                files_unreadable += 1
                continue
            if not payload:
                files_unreadable += 1
                continue
            if not spec_checked:
                if not asn1_path.is_file():
                    raise CatchupError(f"ASN.1 spec not found: {asn1_path}")
                spec_checked = True
            votes_json, blank, null, registered, parse_error = _parse_ballot(
                payload, asn1_path
            )
            if parse_error:
                log.warning(
                    "Ballot %s could not be read (%s). It will be downloaded again.",
                    path,
                    parse_error,
                )
                files_unreadable += 1
                continue
            when = _mtime_iso(path)
            avail = ready.get((uf, muni, zone, section))
            da = ha = principal = None
            if avail is not None:
                da, ha, principal = avail
            dr = hr = None
            hash_status = None
            hash_index = None
            filenames = None
            found = _ea18_hash(data_dir, uf, muni, zone, section, bu_hash)
            if found is not None:
                hash_index, item = found
                dr = item.get("dr")
                hr = item.get("hr")
                hash_status = item.get("st")
                filenames = _filenames_json(item)

            section_key = (uf, muni, zone, section)
            if avail is not None and section_key not in seen_sections:
                seen_sections.add(section_key)
                pending["section_seen"].append(
                    (uf, muni, zone, section, da, ha, principal, when, when, node)
                )
            pending["ea18_hashes"].append(
                (
                    uf, muni, zone, section, bu_hash,
                    da, ha, dr, hr, hash_status, hash_index,
                    filenames, path.name, None,
                    when, when, node,
                )
            )
            pending["bu_results"].append(
                (
                    uf, muni, zone, section, bu_hash,
                    _combine(da, ha), _combine(dr, hr),
                    when, when,
                    votes_json, blank, null, registered,
                    str(path), parse_error, node,
                )
            )
            done.add(identity)
            files_adopted += 1
            if files_adopted % _FLUSH_EVERY == 0:
                await flush()
        if walked:
            log.info("Ballot files in %s: %s", data_dir, walked)
    await flush()
    return files_on_disk, files_adopted, files_unreadable


def _parse_ballot(payload: bytes, asn1_path: Path):
    try:
        votes = parse_bu_bytes(payload, asn1_path)
    except Exception as exc:
        return None, None, None, None, str(exc)
    summary = votes.raw_summary or {
        "candidates": votes.candidates,
        "blank": votes.blank,
        "null": votes.null,
        "total_registered": votes.total_registered,
    }
    return (
        json.dumps(summary, ensure_ascii=False),
        votes.blank,
        votes.null,
        votes.total_registered,
        None,
    )


def format_report(report: CatchupReport) -> list[str]:
    lines = [
        f"Catch-up database: {report.dest}",
        "Sections already saved in each machine folder:",
    ]
    for path, count in report.saved_in_source:
        lines.append(f"  {path.parent}: {count:,}")
    lines.append(f"Sections saved in the catch-up database: {report.sections_done:,}")
    if report.files_on_disk:
        lines.append(
            f"Ballot files on disk: {report.files_on_disk:,}. "
            f"Added from disk because they were not in a database: {report.files_adopted:,}."
        )
    if report.files_adopted:
        lines.append(
            "Those added files keep the file's own clock, which is when the file landed on disk."
        )
    if report.files_unreadable:
        lines.append(
            f"Ballot files that could not be read: {report.files_unreadable:,}. "
            "Those sections will be downloaded again."
        )
    if report.ready_on_list is None:
        lines.append(
            "No state list was saved next to those folders. "
            "The first poll will show how many sections are still open."
        )
    else:
        lines.append(
            f"Ready on the saved state lists: {report.ready_on_list:,}. "
            f"Still to download: {report.still_missing:,}."
        )
    lines.append(
        "New downloads are stored in the catch-up folder. "
        "The machine folders stay where they are; leave them in place."
    )
    return lines

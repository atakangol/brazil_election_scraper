"""Offline merge of per-node SQLite archives into one deduplicated database."""

from __future__ import annotations

import collections
import glob
import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from tse_scraper.db import SCHEMA, migrate_sync_columns
from tse_scraper.models import SectionKey
from tse_scraper.sharding import section_key, shard_of
from tse_scraper.timeutil import iso_sort_key, utc_now_iso

DB_FILENAME = "archive.sqlite3"

PK_COLUMNS: dict[str, tuple[str, ...]] = {
    "section_seen": ("uf", "municipality_code", "zone", "section"),
    "ea18_hashes": ("uf", "municipality_code", "zone", "section", "bu_hash"),
    "bu_results": ("uf", "municipality_code", "zone", "section", "bu_hash"),
}

# Condition (SQL, evaluated on the old row vs ``excluded``) under which the
# incoming row replaces the stored one.
_EARLIER_DISCOVERY = (
    "iso_key(excluded.local_discovery_time) < iso_key({t}.local_discovery_time)"
)
WINNER_SQL: dict[str, str] = {
    "ea18_hashes": _EARLIER_DISCOVERY,
    "bu_results": (
        "(excluded.bu_path IS NOT NULL AND {t}.bu_path IS NULL) OR "
        "((excluded.bu_path IS NULL) = ({t}.bu_path IS NULL) AND "
        + _EARLIER_DISCOVERY
        + ")"
    ),
    # section_seen: discovery fields follow the earliest discoverer,
    # everything else follows the most recent sighting.
    "section_seen": "iso_key(excluded.last_seen_at) > iso_key({t}.last_seen_at)",
}
SECTION_SEEN_EARLIEST = ("first_discovered_at", "node_id")
SECTION_SEEN_EARLIER_SQL = (
    "iso_key(excluded.first_discovered_at) < iso_key({t}.first_discovered_at)"
)


@dataclass
class InputStats:
    path: Path
    node_id: str
    n_shards: int | None
    rows: dict[str, int] = field(default_factory=dict)
    duplicates: dict[str, int] = field(default_factory=dict)


@dataclass
class MergeReport:
    out: Path
    inputs: list[InputStats]
    n_shards: int | None
    done_sections: int
    done_by_shard: dict[int, int]
    expected_sections: int | None = None
    missing_sections: int | None = None
    missing_404: int | None = None
    missing_by_uf: dict[str, int] = field(default_factory=dict)
    missing_by_shard: dict[int, int] = field(default_factory=dict)
    coverage_pct: float | None = None
    archives: list[tuple[Path, int]] = field(default_factory=list)


def resolve_db_inputs(patterns: list[str]) -> list[Path]:
    """Expand globs; accept data dirs (-> archive.sqlite3) or DB files."""
    out: list[Path] = []
    seen: set[Path] = set()
    for pattern in patterns:
        if any(ch in pattern for ch in "*?["):
            matches = sorted(glob.glob(pattern))
            if not matches:
                raise FileNotFoundError(f"No match for {pattern!r}")
        else:
            matches = [pattern]
        for m in matches:
            path = Path(m)
            if path.is_dir():
                path = path / DB_FILENAME
            if not path.is_file():
                raise FileNotFoundError(f"No database at {path}")
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                out.append(path)
    return out


def _merge_ids(a: str | None, b: str | None) -> str | None:
    ids = sorted({p for s in (a, b) if s for p in s.split(",") if p})
    return ",".join(ids) or None


def _table_columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def _meta(conn: sqlite3.Connection, schema: str, key: str) -> str | None:
    row = conn.execute(f"SELECT value FROM {schema}.meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _count(conn: sqlite3.Connection, sql: str) -> int:
    return int(conn.execute(sql).fetchone()[0] or 0)


def _create_output(out: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(out.resolve().as_uri(), uri=True)
    conn.executescript(SCHEMA)
    migrate_sync_columns(conn)
    for table in ("section_seen", "ea18_hashes", "bu_results"):
        cols = set(_table_columns(conn, "main", table))
        if "seen_by" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN seen_by TEXT")
    conn.create_function("iso_key", 1, iso_sort_key, deterministic=True)
    conn.create_function("merge_ids", 2, _merge_ids, deterministic=True)
    conn.commit()
    return conn


def _upsert_sql(table: str, cols: list[str], src_cols: set[str]) -> str:
    pk = PK_COLUMNS[table]
    select_parts = []
    for c in cols:
        if c == "node_id":
            select_parts.append("COALESCE(node_id, :fb)" if "node_id" in src_cols else ":fb")
        elif c == "role":
            # Older archives have no role column; those rows are owned work.
            select_parts.append("COALESCE(role, 'owned')" if "role" in src_cols else "'owned'")
        elif c in src_cols:
            select_parts.append(c)
        else:
            select_parts.append("NULL")
    select_parts.append("COALESCE(node_id, :fb)" if "node_id" in src_cols else ":fb")

    winner = WINNER_SQL[table].format(t=table)
    sets = []
    for c in cols:
        if c in pk:
            continue
        if c == "role":
            # A sample can be the earlier copy, but the section is still owned
            # work if any node downloaded it as its own shard.
            sets.append(
                f"{c} = CASE WHEN excluded.role = 'owned' OR {table}.role = 'owned' "
                f"THEN 'owned' ELSE COALESCE(excluded.role, {table}.role, 'owned') END"
            )
            continue
        cond = winner
        if table == "section_seen" and c in SECTION_SEEN_EARLIEST:
            cond = SECTION_SEEN_EARLIER_SQL.format(t=table)
        sets.append(f"{c} = CASE WHEN {cond} THEN excluded.{c} ELSE {table}.{c} END")
    sets.append(f"seen_by = merge_ids({table}.seen_by, excluded.seen_by)")
    return (
        f"INSERT INTO main.{table} ({', '.join(cols)}, seen_by) "
        f"SELECT {', '.join(select_parts)} FROM inp.{table} WHERE true "
        f"ON CONFLICT({', '.join(pk)}) DO UPDATE SET {', '.join(sets)}"
    )


def merge_databases(
    out: Path,
    inputs: list[Path],
    *,
    emit: Callable[[str], None] = print,
) -> MergeReport:
    out = Path(out)
    if out.exists():
        raise FileExistsError(f"Output {out} already exists")
    if out.resolve() in {p.resolve() for p in inputs}:
        raise ValueError("Output must not be one of the inputs")
    if not inputs:
        raise ValueError("No input databases")
    out.parent.mkdir(parents=True, exist_ok=True)

    conn = _create_output(out)
    stats: list[InputStats] = []
    try:
        for path in inputs:
            # Plain attach (not mode=ro) so rows still in a -wal file are read.
            conn.execute("ATTACH DATABASE ? AS inp", (path.resolve().as_uri(),))
            try:
                node = _meta(conn, "inp", "node_id") or path.parent.name or path.stem
                n_raw = _meta(conn, "inp", "n_shards")
                st = InputStats(path=path, node_id=node, n_shards=int(n_raw) if n_raw else None)
                for table in ("section_seen", "ea18_hashes", "bu_results"):
                    cols = [c for c in _table_columns(conn, "main", table) if c != "seen_by"]
                    src_cols = set(_table_columns(conn, "inp", table))
                    rows_in = _count(conn, f"SELECT COUNT(*) FROM inp.{table}")
                    before = _count(conn, f"SELECT COUNT(*) FROM main.{table}")
                    conn.execute(_upsert_sql(table, cols, src_cols), {"fb": node})
                    after = _count(conn, f"SELECT COUNT(*) FROM main.{table}")
                    st.rows[table] = rows_in
                    st.duplicates[table] = rows_in - (after - before)
                conn.commit()
                stats.append(st)
            finally:
                conn.execute("DETACH DATABASE inp")

        shard_counts = {s.n_shards for s in stats if s.n_shards}
        n_shards = max(shard_counts) if shard_counts else None
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('merged_from', ?)",
            (json.dumps([str(p) for p in inputs]),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('merged_at', ?)",
            (utc_now_iso(),),
        )
        if n_shards:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('n_shards', ?)",
                (str(n_shards),),
            )
        conn.commit()

        report = _build_report(conn, out, stats, n_shards, inputs)
    finally:
        conn.close()

    _print_report(report, shard_counts, emit)
    return report


def _latest_ea16_files(inputs: list[Path]) -> dict[str, Path]:
    latest: dict[str, Path] = {}
    for db_path in inputs:
        ea16_dir = db_path.parent / "raw" / "ea16"
        if not ea16_dir.is_dir():
            continue
        for f in ea16_dir.glob("*.json"):
            uf = f.stem.upper()
            if uf not in latest or f.stat().st_mtime > latest[uf].stat().st_mtime:
                latest[uf] = f
    return latest


def _build_report(
    conn: sqlite3.Connection,
    out: Path,
    stats: list[InputStats],
    n_shards: int | None,
    inputs: list[Path],
) -> MergeReport:
    from tse_scraper.watcher import iter_sections_from_ea16

    done = {
        (r[0].upper(), r[1], r[2], r[3])
        for r in conn.execute(
            "SELECT DISTINCT uf, municipality_code, zone, section "
            "FROM bu_results WHERE bu_path IS NOT NULL"
        )
    }
    n = n_shards or 1
    done_by_shard: dict[int, int] = collections.Counter(
        shard_of(section_key(*k), n) for k in done
    )
    report = MergeReport(
        out=out,
        inputs=stats,
        n_shards=n_shards,
        done_sections=len(done),
        done_by_shard=dict(sorted(done_by_shard.items())),
    )

    ea16_files = _latest_ea16_files(inputs)
    if ea16_files:
        expected: set[tuple[str, str, str, str]] = set()
        for uf, f in ea16_files.items():
            try:
                payload = json.loads(f.read_bytes().decode("utf-8"))
            except (OSError, ValueError):
                continue
            for key, da, ha, _ in iter_sections_from_ea16(payload):
                if not (da and ha):
                    continue
                k = SectionKey(uf, key.municipality_code, key.zone, key.section).padded()
                expected.add((k.uf, k.municipality_code, k.zone, k.section))
        missing = expected - done
        not_published = {
            (r[0].upper(), r[1], r[2], r[3])
            for r in conn.execute(
                "SELECT uf, municipality_code, zone, section FROM section_seen "
                "WHERE fetch_status = 404"
            )
        }
        report.expected_sections = len(expected)
        report.missing_sections = len(missing)
        report.missing_404 = len(missing & not_published)
        report.missing_by_uf = dict(sorted(collections.Counter(k[0] for k in missing).items()))
        report.missing_by_shard = dict(
            sorted(collections.Counter(shard_of(section_key(*k), n) for k in missing).items())
        )
        report.coverage_pct = (
            100.0 * len(expected & done) / len(expected) if expected else 100.0
        )

    for db_path in inputs:
        raw = db_path.parent / "raw"
        count = sum(len(files) for _, _, files in os.walk(raw)) if raw.is_dir() else 0
        report.archives.append((raw, count))
    return report


def _print_report(
    report: MergeReport, shard_counts: set[int], emit: Callable[[str], None]
) -> None:
    emit(f"merged -> {report.out}")
    if len(shard_counts) > 1:
        emit(f"WARNING: inputs disagree on N (n_shards={sorted(shard_counts)})")
    for st in report.inputs:
        rows = ", ".join(f"{t}={n}" for t, n in st.rows.items())
        dups = ", ".join(f"{t}={n}" for t, n in st.duplicates.items())
        emit(f"input {st.path} node={st.node_id} N={st.n_shards}")
        emit(f"  rows: {rows}")
        emit(f"  duplicates: {dups}")
    emit(f"sections with BU: {report.done_sections}")
    emit(
        f"sections per shard (N={report.n_shards or 1}): "
        + ", ".join(f"{s}={c}" for s, c in report.done_by_shard.items())
    )
    if report.expected_sections is None:
        emit("coverage: no raw/ea16 files found next to the inputs")
    else:
        emit(
            f"coverage: {report.coverage_pct:.2f}% of {report.expected_sections} ready "
            f"sections in latest EA16; missing={report.missing_sections} "
            f"(of which EA18 404 / not published={report.missing_404})"
        )
        if report.missing_by_shard:
            emit(
                "  missing per shard: "
                + ", ".join(f"{s}={c}" for s, c in report.missing_by_shard.items())
            )
        if report.missing_by_uf:
            emit(
                "  missing per UF: "
                + ", ".join(f"{u}={c}" for u, c in report.missing_by_uf.items())
            )
    for raw, count in report.archives:
        emit(f"archive {raw}: {count} files (not merged)")

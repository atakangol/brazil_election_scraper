"""Offline merge of per-shard live archives into one night.sqlite.

Every input database is opened strictly read-only (SQLite URI "mode=ro"),
so a shard folder is never written, checkpointed or locked for writing. The
output must be a new file; an existing night.sqlite is refused.

Merging rules per station (election_id, station_key):

* first_seen_utc       earliest first sighting with results on any shard
* first_seen_node      the node that saw it first
* arrival_lower_utc    tightest lower bound: the latest successful poll on ANY
                       shard that is earlier than first_seen_utc (no shard had
                       seen results yet, so the station was still uncounted);
                       assumes the nodes' clocks are NTP-synced
* arrival_window_s     first_seen_utc - arrival_lower_utc
* final row            from the shard whose copy was seen most recently
* doc_upload_utc       earliest RG-2 upload time decoded from the link uniqid
* doc_* HEAD fields    from the owning shard that checked the document
* seen_by              comma-separated node ids that hold the station
"""

from __future__ import annotations

import bisect
import glob
import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from rik_scraper.archive import DB_FILENAME
from rik_scraper.timeutil import iso_sort_key, parse_iso, utc_now_iso

OUT_SCHEMA = """
CREATE TABLE merge_input (
  input_no INTEGER PRIMARY KEY, path TEXT, node_id TEXT, shard_spec TEXT, election_id TEXT,
  sha256 TEXT, bytes INTEGER, polls INTEGER, stations INTEGER
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE poll (
  input_no INTEGER, node_id TEXT, shard_spec TEXT, poll_id INTEGER, election_id TEXT, polled_at_utc TEXT,
  http_status INTEGER, outcome TEXT, bytes INTEGER, payload_sha256 TEXT, rik_filename TEXT,
  rik_file_time_utc TEXT, rows INTEGER, counted INTEGER, new_stations INTEGER, changed_stations INTEGER,
  elapsed_s REAL, error TEXT
);
CREATE TABLE station (
  election_id TEXT NOT NULL, station_key TEXT NOT NULL,
  bm_uid TEXT, bm_broj TEXT, bm_naziv TEXT, opstina TEXT, sifra_opstine TEXT,
  okrug_region TEXT, sifra_okruga_regiona TEXT,
  first_listed_utc TEXT, first_seen_utc TEXT, first_seen_node TEXT,
  arrival_lower_utc TEXT, arrival_window_s REAL,
  last_changed_utc TEXT, last_seen_utc TEXT, change_count INTEGER, has_results INTEGER,
  row_sha256 TEXT, row_json TEXT,
  first_doc_seen_utc TEXT, doc_upload_utc TEXT, doc_url TEXT,
  doc_checked_utc TEXT, doc_http_status INTEGER, doc_bytes INTEGER, doc_last_modified TEXT, doc_checked_by TEXT,
  seen_by TEXT, n_inputs INTEGER,
  PRIMARY KEY (election_id, station_key)
);
CREATE TABLE station_version (
  election_id TEXT NOT NULL, station_key TEXT NOT NULL, row_sha256 TEXT NOT NULL,
  first_observed_utc TEXT NOT NULL, first_observed_node TEXT, row_json TEXT NOT NULL,
  PRIMARY KEY (election_id, station_key, row_sha256)
);
"""

STATION_COLS = (
    "election_id", "station_key", "bm_uid", "bm_broj", "bm_naziv", "opstina", "sifra_opstine",
    "okrug_region", "sifra_okruga_regiona", "owned", "first_listed_utc", "first_seen_utc",
    "first_seen_prev_poll_utc", "last_changed_utc", "last_seen_utc", "change_count", "has_results",
    "row_sha256", "row_json", "first_doc_seen_utc", "doc_upload_utc", "doc_url", "doc_checked_utc",
    "doc_http_status", "doc_bytes", "doc_last_modified",
)


class MergeError(Exception):
    pass


@dataclass
class MergeReport:
    out: Path
    inputs: list[dict] = field(default_factory=list)
    stations: int = 0
    with_results: int = 0
    first_seen_by_node: dict = field(default_factory=dict)
    median_window_s: float | None = None


def resolve_db_inputs(patterns: list[str]) -> list[Path]:
    """Expand globs (cmd.exe does not); accept data dirs (-> archive.sqlite3) or DB files."""
    out: list[Path] = []
    seen: set[Path] = set()
    for pattern in patterns:
        matches = sorted(glob.glob(pattern)) if any(ch in pattern for ch in "*?[") else [pattern]
        if not matches:
            raise FileNotFoundError(f"No match for {pattern!r}")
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


def open_ro(path: Path) -> sqlite3.Connection:
    """Read-only connection; SQLite refuses every write on it."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _key(value):
    return iso_sort_key(value)


def merge_shards(out: Path, inputs: list[Path], *, election_id: str | None = None) -> MergeReport:
    out = Path(out)
    if out.exists():
        raise MergeError(f"{out} already exists. Pick a new output name; existing files are never replaced.")
    resolved_inputs = {p.resolve() for p in inputs}
    if out.resolve() in resolved_inputs:
        raise MergeError("The output cannot be one of the inputs.")
    if not inputs:
        raise MergeError("No input databases.")

    stations: dict[tuple[str, str], list[tuple[str, dict]]] = {}
    versions: dict[tuple[str, str, str], tuple[str, str, str]] = {}
    polls: list[tuple] = []
    ok_times: list[list[str]] = []  # per input: sorted successful poll times (normalised)
    report = MergeReport(out=out)
    for no, path in enumerate(inputs, start=1):
        conn = open_ro(path)
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            node = meta.get("node_id") or path.parent.name
            spec = f"{meta.get('shard_ids', '0')}/{meta.get('n_shards', '1')}"
            eid = meta.get("election_id")
            if election_id and eid and eid != election_id:
                raise MergeError(f"{path} is election {eid}, expected {election_id}")
            election_id = election_id or eid
            n_polls = 0
            for row in conn.execute(
                "SELECT poll_id, election_id, polled_at_utc, http_status, outcome, bytes, payload_sha256, rik_filename,"
                " rik_file_time_utc, rows, counted, new_stations, changed_stations, elapsed_s, error FROM polls"
            ):
                polls.append((no, node, spec, *row))
                n_polls += 1
            ok_times.append(sorted(
                _key(t) for (t,) in conn.execute("SELECT polled_at_utc FROM polls WHERE outcome IN ('ok','unchanged')")
                if _key(t)
            ))
            n_st = 0
            for row in conn.execute(f"SELECT {','.join(STATION_COLS)} FROM stations"):
                rec = dict(zip(STATION_COLS, row))
                stations.setdefault((rec["election_id"], rec["station_key"]), []).append((node, rec))
                n_st += 1
            for eid_v, key, rh, obs, rj in conn.execute(
                "SELECT election_id, station_key, row_sha256, observed_at_utc, row_json FROM station_versions"
            ):
                k = (eid_v, key, rh)
                cur = versions.get(k)
                if cur is None or _key(obs) < _key(cur[0]):
                    versions[k] = (obs, node, rj)
        finally:
            conn.close()
        report.inputs.append({
            "input_no": no, "path": str(path), "node_id": node, "shard_spec": spec, "election_id": eid,
            "sha256": _sha256(path), "bytes": path.stat().st_size, "polls": n_polls, "stations": n_st,
        })

    n_versions: dict[tuple[str, str], int] = {}
    for (e, k, _rh) in versions:
        n_versions[(e, k)] = n_versions.get((e, k), 0) + 1
    merged_rows = []
    windows = []
    for (eid, key), copies in stations.items():
        recs = [r for _, r in copies]
        nodes = sorted({n for n, _ in copies})
        seen = [(n, r) for n, r in copies if r["first_seen_utc"]]
        first_seen = first_node = lower = None
        window = None
        if seen:
            first_node, first_rec = min(seen, key=lambda nr: (_key(nr[1]["first_seen_utc"]), nr[0]))
            first_seen = first_rec["first_seen_utc"]
            fs_key = _key(first_seen)
            lowers = [r["first_seen_prev_poll_utc"] for _, r in seen
                      if r["first_seen_prev_poll_utc"] and _key(r["first_seen_prev_poll_utc"]) < fs_key]
            for times in ok_times:
                i = bisect.bisect_left(times, fs_key)
                if i > 0:
                    lowers.append(times[i - 1])
            if lowers:
                lower = max(lowers, key=_key)
                window = (parse_iso(first_seen) - parse_iso(lower)).total_seconds()
                windows.append(window)
            report.first_seen_by_node[first_node] = report.first_seen_by_node.get(first_node, 0) + 1
        latest = max(recs, key=lambda r: (_key(r["last_seen_utc"]) or "", _key(r["last_changed_utc"]) or ""))
        listed = [r["first_listed_utc"] for r in recs if r["first_listed_utc"]]
        changed = [r["last_changed_utc"] for r in recs if r["last_changed_utc"]]
        doc_seen = [r["first_doc_seen_utc"] for r in recs if r["first_doc_seen_utc"]]
        doc_up = [r["doc_upload_utc"] for r in recs if r["doc_upload_utc"]]
        checked = [(n, r) for n, r in copies if r["doc_checked_utc"]]
        chk_node, chk = (min(checked, key=lambda nr: _key(nr[1]["doc_checked_utc"])) if checked else (None, {}))
        doc_url = next((r["doc_url"] for r in recs if r["doc_url"]), None)
        merged_rows.append((
            eid, key, latest["bm_uid"], latest["bm_broj"], latest["bm_naziv"], latest["opstina"],
            latest["sifra_opstine"], latest["okrug_region"], latest["sifra_okruga_regiona"],
            min(listed, key=_key) if listed else None, first_seen, first_node, lower, window,
            max(changed, key=_key) if changed else None, latest["last_seen_utc"],
            max(max(r["change_count"] or 0 for r in recs), n_versions.get((eid, key), 1) - 1), 1 if any(r["has_results"] for r in recs) else 0,
            latest["row_sha256"], latest["row_json"],
            min(doc_seen, key=_key) if doc_seen else None, min(doc_up) if doc_up else None, doc_url,
            chk.get("doc_checked_utc"), chk.get("doc_http_status"), chk.get("doc_bytes"), chk.get("doc_last_modified"),
            chk_node, ",".join(nodes), len(copies),
        ))

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    if tmp.exists():
        raise MergeError(f"{tmp} exists from an interrupted merge; move it aside first.")
    conn = sqlite3.connect(str(tmp))
    try:
        conn.executescript(OUT_SCHEMA)
        conn.executemany("INSERT INTO merge_input VALUES (?,?,?,?,?,?,?,?,?)",
                         [tuple(i[c] for c in ("input_no", "path", "node_id", "shard_spec", "election_id", "sha256",
                                               "bytes", "polls", "stations")) for i in report.inputs])
        conn.executemany("INSERT INTO poll VALUES (" + ",".join("?" * 18) + ")", polls)
        conn.executemany("INSERT INTO station VALUES (" + ",".join("?" * 30) + ")", merged_rows)
        conn.executemany("INSERT INTO station_version VALUES (?,?,?,?,?,?)",
                         [(e, k, rh, obs, node, rj) for (e, k, rh), (obs, node, rj) in versions.items()])
        conn.executemany("INSERT INTO meta VALUES (?,?)", [
            ("built_utc", utc_now_iso()), ("election_id", election_id or ""),
            ("inputs", json.dumps([i["path"] for i in report.inputs], ensure_ascii=False)),
        ])
        conn.commit()
    finally:
        conn.close()
    tmp.replace(out)
    report.stations = len(merged_rows)
    report.with_results = sum(1 for r in merged_rows if r[10])
    if windows:
        ws = sorted(windows)
        report.median_window_s = ws[len(ws) // 2]
    return report

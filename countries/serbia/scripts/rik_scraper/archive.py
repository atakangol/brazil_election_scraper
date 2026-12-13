"""Per-node live archive: poll RIK's station CSV and record first-seen arrival times.

Every node (shard) polls the same national CSV
(`/export-results/{electionId}/2`), staggered by its shard phase, and writes
only into its own data folder::

    data_r1_shard0of3/
      archive.sqlite3      meta, polls, stations, station_versions
      snapshots.jsonl      append-only poll log
      raw/<utc>_<sha8>.csv raw payload, only when the content changed (never overwritten)

RIK sends no ETag / Last-Modified and ignores conditional requests (tested
2026-12-12), so changes are detected by SHA-256 of the payload. RIK also
overwrote `vreme_unosa_rezultata` with one batch value after the Oct 2026 count,
which is why we keep our own clocks:

* `first_seen_utc`          first poll in which the station had results
* `first_seen_prev_poll_utc` previous successful poll (lower bound of the arrival window)
* `doc_upload_utc`          upload time decoded from the RG-2 link's uniqid (no request needed)
* `doc_*` HEAD fields     optional per-station document check, only for stations
                           this shard owns (crc32(station_key) % N in K)

"Has results" = `glasali_biraci` non-empty (same rule as the izborna-analiza archiver).
The row hash excludes the link columns unless --hash-links is set, because the
minutes PDFs are attached after the numbers.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from rik_scraper.docs import earliest_upload_utc, parse_doc_links
from rik_scraper.rikhttp import Fetcher, HttpResponse, export_url, urllib_fetch
from rik_scraper.sharding import ShardFilter, row_station_key
from rik_scraper.timeutil import BELGRADE, to_iso, utc_now_iso

DB_FILENAME = "archive.sqlite3"
SCHEMA_VERSION = "2"
LINK_COLS = frozenset({"zapisnik_link", "korekcija_dokument_link"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS polls (
  poll_id INTEGER PRIMARY KEY AUTOINCREMENT,
  election_id TEXT NOT NULL,
  node_id TEXT,
  shard_spec TEXT,
  polled_at_utc TEXT NOT NULL,
  http_status INTEGER,
  outcome TEXT NOT NULL,            -- ok | unchanged | not_modified | unavailable | error
  bytes INTEGER,
  payload_sha256 TEXT,
  rik_filename TEXT,               -- Content-Disposition filename, Europe/Belgrade local time
  rik_file_time_utc TEXT,
  etag TEXT,
  last_modified TEXT,
  cache_status TEXT,
  rows INTEGER,
  counted INTEGER,
  new_stations INTEGER,
  changed_stations INTEGER,
  docs_checked INTEGER,
  elapsed_s REAL,
  error TEXT
);
CREATE TABLE IF NOT EXISTS stations (
  election_id TEXT NOT NULL,
  station_key TEXT NOT NULL,
  bm_uid TEXT, bm_broj TEXT, bm_naziv TEXT, opstina TEXT, sifra_opstine TEXT,
  okrug_region TEXT, sifra_okruga_regiona TEXT,
  owned INTEGER NOT NULL DEFAULT 1,
  first_listed_utc TEXT,
  first_seen_utc TEXT,
  first_seen_prev_poll_utc TEXT,
  first_seen_poll_id INTEGER,
  last_changed_utc TEXT,
  last_seen_utc TEXT,
  poll_count INTEGER NOT NULL DEFAULT 0,
  seen_count INTEGER NOT NULL DEFAULT 0,
  change_count INTEGER NOT NULL DEFAULT 0,
  has_results INTEGER NOT NULL DEFAULT 0,
  row_sha256 TEXT,
  row_json TEXT,
  doc_count INTEGER NOT NULL DEFAULT 0,
  first_doc_seen_utc TEXT,
  doc_upload_utc TEXT,
  doc_url TEXT,
  doc_checked_utc TEXT,
  doc_http_status INTEGER,
  doc_bytes INTEGER,
  doc_last_modified TEXT,
  PRIMARY KEY (election_id, station_key)
);
CREATE TABLE IF NOT EXISTS station_versions (
  election_id TEXT NOT NULL,
  station_key TEXT NOT NULL,
  version INTEGER NOT NULL,
  poll_id INTEGER NOT NULL,
  observed_at_utc TEXT NOT NULL,
  row_sha256 TEXT NOT NULL,
  row_json TEXT NOT NULL,
  PRIMARY KEY (election_id, station_key, version)
);
"""

POLL_COLS = (
    "election_id", "node_id", "shard_spec", "polled_at_utc", "http_status", "outcome", "bytes",
    "payload_sha256", "rik_filename", "rik_file_time_utc", "etag", "last_modified", "cache_status",
    "rows", "counted", "new_stations", "changed_stations", "docs_checked", "elapsed_s", "error",
)


class LayoutMismatch(Exception):
    """The data folder was created for another election, shard layout or node."""


def rik_filename_to_utc(name: str | None) -> str | None:
    """'13:03:00_12.12.2026.csv' (Europe/Belgrade local time) -> UTC ISO."""
    if not name or BELGRADE is None:
        return None
    m = re.search(r"(\d{2})[:_](\d{2})[:_](\d{2})_(\d{2})\.(\d{2})\.(\d{4})", name)
    if not m:
        return None
    from datetime import datetime

    hh, mm, ss, dd, mo, yy = map(int, m.groups())
    try:
        return to_iso(datetime(yy, mo, dd, hh, mm, ss, tzinfo=BELGRADE))
    except ValueError:
        return None


def parse_csv(raw: bytes) -> tuple[list[str], list[dict]]:
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = reader.fieldnames or []
    if not header or header[0].strip() != "bm_uid":
        raise ValueError(f"unexpected header: {header[:3]!r}")
    rows = []
    for r in reader:
        if None in r:
            raise ValueError("row has more fields than header")
        rows.append({k: (v if v is not None else "") for k, v in r.items()})
    return header, rows


def row_hash(row: dict, hash_links: bool) -> str:
    items = [(k, (v or "").strip()) for k, v in sorted(row.items()) if hash_links or k not in LINK_COLS]
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode("utf-8")).hexdigest()


def has_results(row: dict) -> bool:
    return bool((row.get("glasali_biraci") or "").strip())


@dataclass
class PollConfig:
    election_id: str
    data_dir: Path
    shard: ShardFilter = ShardFilter()
    node_id: str = "node"
    round_no: int = 1
    hash_links: bool = False
    save_raw: bool = True
    timeout: float = 60.0
    check_docs: bool = False
    doc_budget: int = 40


class LiveArchive:
    def __init__(
        self,
        cfg: PollConfig,
        *,
        fetcher: Fetcher = urllib_fetch,
        clock: Callable[[], str] = utc_now_iso,
        force_layout: bool = False,
    ) -> None:
        self.cfg = cfg
        self.eid = str(cfg.election_id)
        self.url = export_url(self.eid, 2)
        self.dir = Path(cfg.data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir = self.dir / "raw"
        self.fetcher = fetcher
        self.clock = clock
        self.db = sqlite3.connect(str(self.dir / DB_FILENAME))
        try:
            self.db.executescript(SCHEMA)
            self._check_layout(force_layout)
            self.db.commit()
        except Exception:
            self.db.close()
            raise
        self.last_sha: str | None = None
        self.prev_ok_poll_utc: str | None = None
        row = self.db.execute(
            "SELECT payload_sha256, polled_at_utc FROM polls WHERE election_id=? AND outcome IN ('ok','unchanged') "
            "ORDER BY poll_id DESC LIMIT 1",
            (self.eid,),
        ).fetchone()
        if row:
            self.last_sha, self.prev_ok_poll_utc = row

    # -- layout guard (Brazil: a node refuses to run if --shard/--node-id differ) --
    def _check_layout(self, force: bool) -> None:
        want = {
            "schema_version": SCHEMA_VERSION,
            "election_id": self.eid,
            "round": str(self.cfg.round_no),
            "shard_ids": ",".join(str(i) for i in sorted(self.cfg.shard.ids)),
            "n_shards": str(self.cfg.shard.n),
            "node_id": self.cfg.node_id,
        }
        have = dict(self.db.execute("SELECT key, value FROM meta").fetchall())
        diffs = {k: (have[k], v) for k, v in want.items() if k in have and have[k] != v and k != "schema_version"}
        if diffs and not force:
            detail = ", ".join(f"{k}: stored {a!r} vs requested {b!r}" for k, (a, b) in diffs.items())
            raise LayoutMismatch(
                f"{self.dir} was created with a different layout ({detail}). "
                "Use another --data-dir, or pass --force-layout if this is intended."
            )
        if "created_utc" not in have:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('created_utc', ?)", (utc_now_iso(),))
        for k, v in want.items():
            if k not in have or force:
                self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (k, v))

    def _log_poll(self, rec: dict) -> int:
        full = {"election_id": self.eid, "node_id": self.cfg.node_id, "shard_spec": self.cfg.shard.spec, **rec}
        cur = self.db.execute(
            f"INSERT INTO polls ({','.join(POLL_COLS)}) VALUES ({','.join('?' * len(POLL_COLS))})",
            [full.get(c) for c in POLL_COLS],
        )
        return int(cur.lastrowid)

    def _finish(self, poll_id: int) -> None:
        row = self.db.execute(f"SELECT {','.join(POLL_COLS)} FROM polls WHERE poll_id=?", (poll_id,)).fetchone()
        with (self.dir / "snapshots.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"poll_id": poll_id, **dict(zip(POLL_COLS, row))}, ensure_ascii=False) + "\n")
        self.db.commit()

    def _save_raw(self, polled_at: str, sha: str, body: bytes) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        stamp = polled_at.replace(":", "").replace("-", "").replace(".", "")
        path = self.raw_dir / f"{stamp}_{sha[:8]}.csv"
        try:
            with path.open("xb") as f:  # never overwrite an existing raw snapshot
                f.write(body)
        except FileExistsError:
            pass

    def poll_once(self) -> dict:
        t0 = time.monotonic()
        polled_at = self.clock()
        rec: dict = {"polled_at_utc": polled_at}
        try:
            resp: HttpResponse = self.fetcher("GET", self.url, {"Accept": "text/csv, application/json, */*"}, self.cfg.timeout)
        except Exception as exc:
            rec.update(outcome="error", error=f"{type(exc).__name__}: {exc}", elapsed_s=round(time.monotonic() - t0, 3))
            pid = self._log_poll(rec)
            rec["poll_id"] = pid
            self._finish(pid)
            return rec
        h, body, status = resp.headers, resp.body or b"", resp.status
        m = re.search(r'filename="?([^";]+)', h.get("content-disposition", ""))
        fname = m.group(1) if m else None
        rec.update(
            http_status=status, bytes=len(body), etag=h.get("etag"), last_modified=h.get("last-modified"),
            cache_status=h.get("x-cache-status"), rik_filename=fname, rik_file_time_utc=rik_filename_to_utc(fname),
        )
        looks_csv = body.lstrip(b"\xef\xbb\xbf").startswith(b"bm_uid")
        if status != 200 or not looks_csv:
            outcome = "unavailable" if status in (403, 404, 500, 503) else "error"
            rec.update(
                outcome=outcome,
                error=f"HTTP {status}, content-type={h.get('content-type')}, body[:80]={body[:80]!r}",
                elapsed_s=round(time.monotonic() - t0, 3),
            )
            pid = self._log_poll(rec)
            rec["poll_id"] = pid
            self._finish(pid)
            return rec
        sha = hashlib.sha256(body).hexdigest()
        rec["payload_sha256"] = sha
        try:
            _, rows = parse_csv(body)
        except Exception as exc:
            rec.update(outcome="error", error=f"parse: {exc}", elapsed_s=round(time.monotonic() - t0, 3))
            pid = self._log_poll(rec)
            rec["poll_id"] = pid
            self._finish(pid)
            return rec
        rec.update(rows=len(rows), counted=sum(1 for r in rows if has_results(r)))
        unchanged = sha == self.last_sha
        poll_id = self._log_poll({**rec, "outcome": "unchanged" if unchanged else "ok"})
        new_n, chg_n = self._apply_rows(rows, poll_id, polled_at) if not unchanged else self._touch_all(polled_at)
        docs_checked = self._check_docs(polled_at) if self.cfg.check_docs else 0
        if not unchanged and self.cfg.save_raw:
            self._save_raw(polled_at, sha, body)
        elapsed = round(time.monotonic() - t0, 3)
        self.db.execute(
            "UPDATE polls SET new_stations=?, changed_stations=?, docs_checked=?, elapsed_s=? WHERE poll_id=?",
            (new_n, chg_n, docs_checked, elapsed, poll_id),
        )
        self._finish(poll_id)
        self.last_sha = sha
        self.prev_ok_poll_utc = polled_at
        rec.update(outcome="unchanged" if unchanged else "ok", new_stations=new_n, changed_stations=chg_n,
                   docs_checked=docs_checked, elapsed_s=elapsed, poll_id=poll_id)
        return rec

    def _touch_all(self, polled_at: str) -> tuple[int, int]:
        self.db.execute(
            "UPDATE stations SET poll_count=poll_count+1, seen_count=seen_count+has_results, last_seen_utc=? "
            "WHERE election_id=?",
            (polled_at, self.eid),
        )
        return 0, 0

    def _apply_rows(self, rows: list[dict], poll_id: int, polled_at: str) -> tuple[int, int]:
        eid, prev = self.eid, self.prev_ok_poll_utc
        existing = {
            k: (rh, fs, fd)
            for k, rh, fs, fd in self.db.execute(
                "SELECT station_key, row_sha256, first_seen_utc, first_doc_seen_utc FROM stations WHERE election_id=?",
                (eid,),
            )
        }
        new_n = chg_n = 0
        for r in rows:
            key = row_station_key(r)
            rh = row_hash(r, self.cfg.hash_links)
            hr = has_results(r)
            rj = json.dumps(r, ensure_ascii=False)
            docs = parse_doc_links(r.get("zapisnik_link"))
            doc_url = docs[0][1] if docs else None
            doc_up = earliest_upload_utc(r.get("zapisnik_link"))
            if key not in existing:
                self.db.execute(
                    "INSERT INTO stations (election_id, station_key, bm_uid, bm_broj, bm_naziv, opstina, sifra_opstine,"
                    " okrug_region, sifra_okruga_regiona, owned, first_listed_utc, first_seen_utc, first_seen_prev_poll_utc,"
                    " first_seen_poll_id, last_changed_utc, last_seen_utc, poll_count, seen_count, change_count,"
                    " has_results, row_sha256, row_json, doc_count, first_doc_seen_utc, doc_upload_utc, doc_url)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (eid, key, r.get("bm_uid"), r.get("bm_broj"), r.get("bm_naziv"), r.get("opstina"),
                     r.get("sifra_opstine"), r.get("okrug_region"), r.get("sifra_okruga_regiona"),
                     1 if self.cfg.shard.owns_key(key) else 0, polled_at,
                     polled_at if hr else None, prev if hr else None, poll_id if hr else None,
                     polled_at if hr else None, polled_at, 1, 1 if hr else 0, 0, 1 if hr else 0, rh, rj,
                     len(docs), polled_at if docs else None, doc_up, doc_url),
                )
                if hr:
                    new_n += 1
                    self.db.execute("INSERT INTO station_versions VALUES (?,?,?,?,?,?,?)", (eid, key, 1, poll_id, polled_at, rh, rj))
                existing[key] = (rh, polled_at if hr else None, polled_at if docs else None)
                continue
            old_rh, old_fs, old_fd = existing[key]
            if docs and old_fd is None:
                self.db.execute(
                    "UPDATE stations SET first_doc_seen_utc=?, doc_upload_utc=?, doc_url=?, doc_count=? "
                    "WHERE election_id=? AND station_key=?",
                    (polled_at, doc_up, doc_url, len(docs), eid, key),
                )
            elif docs:
                self.db.execute(
                    "UPDATE stations SET doc_count=? WHERE election_id=? AND station_key=?", (len(docs), eid, key)
                )
            if old_fs is None and hr:  # listed before, results arrive now
                self.db.execute(
                    "UPDATE stations SET first_seen_utc=?, first_seen_prev_poll_utc=?, first_seen_poll_id=?,"
                    " last_changed_utc=?, has_results=1, row_sha256=?, row_json=?, poll_count=poll_count+1,"
                    " seen_count=seen_count+1, last_seen_utc=?, bm_uid=?, bm_naziv=? WHERE election_id=? AND station_key=?",
                    (polled_at, prev, poll_id, polled_at, rh, rj, polled_at, r.get("bm_uid"), r.get("bm_naziv"), eid, key),
                )
                self.db.execute("INSERT INTO station_versions VALUES (?,?,?,?,?,?,?)", (eid, key, 1, poll_id, polled_at, rh, rj))
                new_n += 1
                existing[key] = (rh, polled_at, old_fd or (polled_at if docs else None))
            elif hr and rh != old_rh:  # correction / re-entry
                self.db.execute(
                    "UPDATE stations SET last_changed_utc=?, row_sha256=?, row_json=?, change_count=change_count+1,"
                    " poll_count=poll_count+1, seen_count=seen_count+1, last_seen_utc=?, has_results=1"
                    " WHERE election_id=? AND station_key=?",
                    (polled_at, rh, rj, polled_at, eid, key),
                )
                v = self.db.execute(
                    "SELECT COALESCE(MAX(version),0)+1 FROM station_versions WHERE election_id=? AND station_key=?",
                    (eid, key),
                ).fetchone()[0]
                self.db.execute("INSERT INTO station_versions VALUES (?,?,?,?,?,?,?)", (eid, key, v, poll_id, polled_at, rh, rj))
                chg_n += 1
                existing[key] = (rh, old_fs, old_fd or (polled_at if docs else None))
            else:
                self.db.execute(
                    "UPDATE stations SET poll_count=poll_count+1, seen_count=seen_count+?, last_seen_utc=?,"
                    " row_sha256=CASE WHEN ? THEN ? ELSE row_sha256 END, row_json=CASE WHEN ? THEN ? ELSE row_json END"
                    " WHERE election_id=? AND station_key=?",
                    (1 if hr else 0, polled_at, 0 if hr else 1, rh, 0 if hr else 1, rj, eid, key),
                )
                if docs and old_fd is None:
                    existing[key] = (old_rh, old_fs, polled_at)
        return new_n, chg_n

    def _check_docs(self, polled_at: str) -> int:
        """HEAD the RG-2 PDF of owned stations once (budgeted per poll)."""
        todo = self.db.execute(
            "SELECT station_key, doc_url FROM stations WHERE election_id=? AND owned=1 AND doc_url IS NOT NULL "
            "AND doc_checked_utc IS NULL ORDER BY first_doc_seen_utc, station_key LIMIT ?",
            (self.eid, max(0, self.cfg.doc_budget)),
        ).fetchall()
        for key, url in todo:
            try:
                resp = self.fetcher("HEAD", url, {}, min(self.cfg.timeout, 30.0))
                status = resp.status
                size = resp.headers.get("content-length")
                lm = resp.headers.get("last-modified")
            except Exception:
                status, size, lm = -1, None, None
            self.db.execute(
                "UPDATE stations SET doc_checked_utc=?, doc_http_status=?, doc_bytes=?, doc_last_modified=? "
                "WHERE election_id=? AND station_key=?",
                (polled_at, status, int(size) if size and str(size).isdigit() else None, lm, self.eid, key),
            )
        return len(todo)

    def summary(self) -> dict:
        n, seen, changes, owned, docs = self.db.execute(
            "SELECT COUNT(*), SUM(first_seen_utc IS NOT NULL), SUM(change_count), SUM(owned), SUM(doc_url IS NOT NULL) "
            "FROM stations WHERE election_id=?",
            (self.eid,),
        ).fetchone()
        polls = self.db.execute("SELECT COUNT(*) FROM polls WHERE election_id=?", (self.eid,)).fetchone()[0]
        return {
            "election_id": self.eid, "node_id": self.cfg.node_id, "shard": self.cfg.shard.spec,
            "polls": polls, "stations": n or 0, "stations_with_results": seen or 0, "row_changes": changes or 0,
            "owned_stations": owned or 0, "stations_with_docs": docs or 0, "db": str(self.dir / DB_FILENAME),
        }

    def close(self) -> None:
        self.db.close()

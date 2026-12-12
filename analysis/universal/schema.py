"""Canonical ballot-box schema: contract, loader, validator and writer.

A canonical election is one folder (countries/<nation>/data/canonical/<slug>/):

    meta.json     country, election_id, election_slug, election_type, date, round,
                  unit_label, contestants [{id, name, short_name, group}], arrival_source
    stations.csv  one row per ballot box (STATION_COLUMNS)
    votes.csv     long format: station_id, contestant_id, votes
    features.csv  optional: station_id, <numeric feature columns...>

CSV files are UTF-8 (a BOM is tolerated on read, never written), comma-separated,
header row first. Integers are plain base-10; an empty cell means "unknown".
arrival_ts_utc is ISO 8601 with an explicit UTC designator ("Z" or "+00:00");
empty means the arrival time is unknown.

No country-specific names belong here.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

SCHEMA_VERSION = "1.0"

META_FILE = "meta.json"
STATIONS_FILE = "stations.csv"
VOTES_FILE = "votes.csv"
FEATURES_FILE = "features.csv"

META_REQUIRED = (
    "country", "election_id", "election_slug", "election_type", "date", "round",
    "unit_label", "contestants", "arrival_source",
)
CONTESTANT_KEYS = ("id", "name", "short_name", "group")
STATION_COLUMNS = (
    "station_id", "admin1_code", "admin1_name", "admin2_code", "admin2_name", "station_name",
    "registered", "turnout", "ballots_in_box", "valid_votes", "invalid_votes", "arrival_ts_utc",
)
INT_COLUMNS = ("registered", "turnout", "ballots_in_box", "valid_votes", "invalid_votes")
VOTE_COLUMNS = ("station_id", "contestant_id", "votes")
# Recommended (not enforced) values for meta.arrival_source.
# Country-specific detail (which column or document) goes in meta.arrival_source_detail.
KNOWN_ARRIVAL_SOURCES = frozenset({
    "live_first_seen",        # our own scraper's first poll that showed the box with results
    "official_entry_time",    # the authority's per-box result entry timestamp
    "document_upload_proxy",  # upload time of the box's signed tally sheet / minutes
    "file_order",             # only the order of rows in an official file
    "none",
})


class SchemaError(Exception):
    """The folder cannot be read as a canonical election."""


@dataclass
class ValidationReport:
    path: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {"path": self.path, "ok": self.ok, "errors": self.errors, "warnings": self.warnings, "stats": self.stats}


@dataclass
class Election:
    path: Path
    meta: dict
    stations: list[dict]                     # STATION_COLUMNS; ints/None for INT_COLUMNS, datetime/None for arrival
    votes: dict[str, dict[str, int]]         # station_id -> contestant_id -> votes
    features: dict[str, dict[str, float]] = field(default_factory=dict)
    feature_names: list[str] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return str(self.meta.get("election_slug") or self.path.name)

    @property
    def label(self) -> str:
        return f"{self.meta.get('country', '?')}/{self.slug}"

    @property
    def contestant_ids(self) -> list[str]:
        return [str(c["id"]) for c in self.meta.get("contestants", [])]

    def contestant_name(self, cid: str, short: bool = True) -> str:
        for c in self.meta.get("contestants", []):
            if str(c["id"]) == cid:
                name = str((c.get("short_name") if short else None) or c.get("name") or cid)
                return name if not short or len(name) <= 40 else name[:39] + "…"
        return cid

    @property
    def station_ids(self) -> list[str]:
        return [s["station_id"] for s in self.stations]

    def by_id(self) -> dict[str, dict]:
        return {s["station_id"]: s for s in self.stations}

    def totals(self) -> dict[str, int]:
        tot = {cid: 0 for cid in self.contestant_ids}
        for row in self.votes.values():
            for cid, v in row.items():
                tot[cid] = tot.get(cid, 0) + v
        return tot

    def shares(self) -> dict[str, float]:
        tot = self.totals()
        s = sum(tot.values())
        return {cid: (v / s if s else 0.0) for cid, v in tot.items()}


# --------------------------------------------------------------------------- parsing helpers
def parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    v = str(value).strip()
    if v == "":
        return None
    return int(v)


def parse_ts(value: str | None) -> datetime | None:
    """Parse an ISO 8601 UTC timestamp. Empty -> None. A naive time is rejected."""
    if value is None or str(value).strip() == "":
        return None
    v = str(value).strip()
    if v.endswith("Z") or v.endswith("z"):
        v = v[:-1] + "+00:00"
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is None:
        raise ValueError(f"timestamp without UTC designator: {value!r}")
    return dt.astimezone(timezone.utc)


def format_ts(dt: datetime | None) -> str:
    if dt is None:
        return ""
    dt = dt.astimezone(timezone.utc)
    spec = "microseconds" if dt.microsecond else "seconds"
    return dt.isoformat(timespec=spec).replace("+00:00", "Z")


def _read_csv(path: Path) -> tuple[list[str], list[dict]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        return list(reader.fieldnames or []), rows


def _read_meta(folder: Path) -> dict:
    p = folder / META_FILE
    if not p.is_file():
        raise SchemaError(f"missing {p}")
    try:
        meta = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise SchemaError(f"{p}: invalid JSON ({exc})") from exc
    if not isinstance(meta, dict):
        raise SchemaError(f"{p}: top level must be an object")
    return meta


# --------------------------------------------------------------------------- validation
def validate(folder: str | Path, *, max_examples: int = 5) -> ValidationReport:
    """Check a canonical election folder against the contract. Never raises on bad data."""
    folder = Path(folder)
    rep = ValidationReport(path=str(folder))
    err, warn = rep.errors.append, rep.warnings.append

    def examples(items: list) -> str:
        more = f" (+{len(items) - max_examples} more)" if len(items) > max_examples else ""
        return ", ".join(map(str, items[:max_examples])) + more

    try:
        meta = _read_meta(folder)
    except SchemaError as exc:
        err(str(exc))
        return rep
    for key in META_REQUIRED:
        if key not in meta:
            err(f"meta.json: missing key '{key}'")
    contestants = meta.get("contestants") or []
    cids: list[str] = []
    if not isinstance(contestants, list) or not contestants:
        err("meta.json: 'contestants' must be a non-empty list")
        contestants = []
    for i, c in enumerate(contestants):
        if not isinstance(c, dict) or "id" not in c or "name" not in c:
            err(f"meta.json: contestants[{i}] needs at least 'id' and 'name'")
            continue
        for k in CONTESTANT_KEYS:
            if k not in c:
                warn(f"meta.json: contestants[{i}] has no '{k}'")
        cids.append(str(c["id"]))
    dup = sorted({c for c in cids if cids.count(c) > 1})
    if dup:
        err(f"meta.json: duplicate contestant ids: {examples(dup)}")
    if meta.get("election_slug") and meta.get("election_slug") != folder.name:
        warn(f"meta.json: election_slug '{meta.get('election_slug')}' differs from folder name '{folder.name}'")
    if meta.get("arrival_source") and meta["arrival_source"] not in KNOWN_ARRIVAL_SOURCES:
        warn(f"meta.json: arrival_source '{meta['arrival_source']}' is not one of the recommended values")
    if "date" in meta:
        try:
            datetime.fromisoformat(str(meta["date"]))
        except ValueError:
            err(f"meta.json: date '{meta['date']}' is not ISO YYYY-MM-DD")

    # stations.csv
    sp = folder / STATIONS_FILE
    station_ids: set[str] = set()
    if not sp.is_file():
        err(f"missing {sp}")
    else:
        cols, rows = _read_csv(sp)
        missing = [c for c in STATION_COLUMNS if c not in cols]
        if missing:
            err(f"stations.csv: missing columns {missing}")
        extra = [c for c in cols if c not in STATION_COLUMNS]
        if extra:
            warn(f"stations.csv: extra columns ignored by analysis: {extra}")
        if not rows:
            err("stations.csv: no rows")
        dups, bad_int, neg, bad_ts, blank_id = [], [], [], [], 0
        n_arrival = 0
        for r in rows:
            sid = (r.get("station_id") or "").strip()
            if not sid:
                blank_id += 1
                continue
            if sid in station_ids:
                dups.append(sid)
            station_ids.add(sid)
            for c in INT_COLUMNS:
                if c not in r:
                    continue
                try:
                    v = parse_int(r[c])
                except ValueError:
                    bad_int.append(f"{sid}:{c}={r[c]!r}")
                    continue
                if v is not None and v < 0:
                    neg.append(f"{sid}:{c}={v}")
            if "arrival_ts_utc" in r:
                try:
                    if parse_ts(r["arrival_ts_utc"]) is not None:
                        n_arrival += 1
                except ValueError:
                    bad_ts.append(f"{sid}:{r['arrival_ts_utc']!r}")
        if blank_id:
            err(f"stations.csv: {blank_id} rows with empty station_id")
        if dups:
            err(f"stations.csv: duplicate station_id: {examples(dups)}")
        if bad_int:
            err(f"stations.csv: non-integer values: {examples(bad_int)}")
        if neg:
            err(f"stations.csv: negative values: {examples(neg)}")
        if bad_ts:
            err(f"stations.csv: bad arrival_ts_utc: {examples(bad_ts)}")
        rep.stats.update(stations=len(station_ids), stations_with_arrival=n_arrival)
        if station_ids and n_arrival == 0:
            warn("stations.csv: no arrival_ts_utc values; backtest will fall back to file order")

    # votes.csv
    vp = folder / VOTES_FILE
    if not vp.is_file():
        err(f"missing {vp}")
    else:
        cols, rows = _read_csv(vp)
        missing = [c for c in VOTE_COLUMNS if c not in cols]
        if missing:
            err(f"votes.csv: missing columns {missing}")
        unknown_st, unknown_c, bad, pairs, dup_pairs = [], [], [], set(), []
        cid_set = set(cids)
        for r in rows:
            sid, cid = (r.get("station_id") or "").strip(), (r.get("contestant_id") or "").strip()
            if station_ids and sid not in station_ids:
                unknown_st.append(sid)
            if cid_set and cid not in cid_set:
                unknown_c.append(cid)
            try:
                v = parse_int(r.get("votes"))
                if v is None or v < 0:
                    bad.append(f"{sid}/{cid}={r.get('votes')!r}")
            except ValueError:
                bad.append(f"{sid}/{cid}={r.get('votes')!r}")
            if (sid, cid) in pairs:
                dup_pairs.append(f"{sid}/{cid}")
            pairs.add((sid, cid))
        if unknown_st:
            err(f"votes.csv: {len(unknown_st)} rows reference unknown station_id: {examples(sorted(set(unknown_st)))}")
        if unknown_c:
            err(f"votes.csv: {len(unknown_c)} rows reference unknown contestant_id: {examples(sorted(set(unknown_c)))}")
        if bad:
            err(f"votes.csv: invalid vote counts: {examples(bad)}")
        if dup_pairs:
            err(f"votes.csv: duplicate (station_id, contestant_id): {examples(dup_pairs)}")
        with_votes = {s for s, _ in pairs}
        no_votes = sorted(station_ids - with_votes)
        if no_votes:
            warn(f"votes.csv: {len(no_votes)} stations have no vote rows: {examples(no_votes)}")
        rep.stats.update(vote_rows=len(rows), contestants=len(cids))

    # features.csv (optional)
    fp = folder / FEATURES_FILE
    if fp.is_file():
        cols, rows = _read_csv(fp)
        if not cols or cols[0] != "station_id":
            err("features.csv: first column must be station_id")
        else:
            bad = []
            for r in rows:
                for c in cols[1:]:
                    v = (r.get(c) or "").strip()
                    if v == "":
                        continue
                    try:
                        if not math.isfinite(float(v)):
                            bad.append(f"{r['station_id']}:{c}")
                    except ValueError:
                        bad.append(f"{r['station_id']}:{c}={v!r}")
            if bad:
                err(f"features.csv: non-numeric values: {examples(bad)}")
            unknown = sorted({r["station_id"] for r in rows} - station_ids) if station_ids else []
            if unknown:
                warn(f"features.csv: {len(unknown)} rows for unknown stations: {examples(unknown)}")
            rep.stats.update(features=len(cols) - 1, feature_rows=len(rows))
    return rep


# --------------------------------------------------------------------------- loading
def load_election(folder: str | Path, *, check: bool = True) -> Election:
    """Load a canonical folder. With check=True a failing validation raises SchemaError."""
    folder = Path(folder)
    if check:
        rep = validate(folder)
        if not rep.ok:
            raise SchemaError(f"{folder} is not a valid canonical election:\n  - " + "\n  - ".join(rep.errors))
    meta = _read_meta(folder)
    _, srows = _read_csv(folder / STATIONS_FILE)
    stations = []
    for r in srows:
        s = {c: (r.get(c) or "").strip() for c in STATION_COLUMNS}
        for c in INT_COLUMNS:
            s[c] = parse_int(s[c])
        s["arrival_ts_utc"] = parse_ts(s["arrival_ts_utc"])
        stations.append(s)
    votes: dict[str, dict[str, int]] = {s["station_id"]: {} for s in stations}
    _, vrows = _read_csv(folder / VOTES_FILE)
    for r in vrows:
        votes.setdefault(r["station_id"].strip(), {})[r["contestant_id"].strip()] = int(r["votes"])
    features: dict[str, dict[str, float]] = {}
    names: list[str] = []
    fp = folder / FEATURES_FILE
    if fp.is_file():
        cols, frows = _read_csv(fp)
        names = cols[1:]
        for r in frows:
            features[r["station_id"].strip()] = {
                c: float(r[c]) for c in names if (r.get(c) or "").strip() != ""
            }
    return Election(path=folder, meta=meta, stations=stations, votes=votes, features=features, feature_names=names)


# --------------------------------------------------------------------------- writing (for adapters)
def write_election(
    folder: str | Path,
    meta: dict,
    stations: Iterable[dict],
    votes: Iterable[tuple[str, str, int]],
    features: dict[str, dict[str, float]] | None = None,
    feature_names: list[str] | None = None,
    *,
    overwrite: bool = False,
) -> Path:
    """Write a canonical folder. Refuses to replace existing files unless overwrite=True."""
    folder = Path(folder)
    targets = [folder / META_FILE, folder / STATIONS_FILE, folder / VOTES_FILE]
    if features:
        targets.append(folder / FEATURES_FILE)
    existing = [p for p in targets if p.exists()]
    if existing and not overwrite:
        raise FileExistsError(f"refusing to overwrite {[str(p) for p in existing]} (pass overwrite=True / --overwrite)")
    folder.mkdir(parents=True, exist_ok=True)
    meta = dict(meta)
    meta.setdefault("schema_version", SCHEMA_VERSION)
    meta.setdefault("election_slug", folder.name)
    (folder / META_FILE).write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    with (folder / STATIONS_FILE).open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(STATION_COLUMNS)
        for s in stations:
            row = []
            for c in STATION_COLUMNS:
                v = s.get(c)
                if c == "arrival_ts_utc" and isinstance(v, datetime):
                    v = format_ts(v)
                row.append("" if v is None else v)
            w.writerow(row)
    with (folder / VOTES_FILE).open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(VOTE_COLUMNS)
        for sid, cid, v in votes:
            w.writerow((sid, cid, int(v)))
    if features:
        names = feature_names or sorted({k for row in features.values() for k in row})
        with (folder / FEATURES_FILE).open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["station_id", *names])
            for sid, row in features.items():
                w.writerow([sid, *("" if row.get(n) is None else f"{row[n]:.6g}" for n in names)])
    return folder

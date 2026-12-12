"""Serbia -> universal canonical ballot-box folders.

Reads (never modifies) the Serbian sources under countries/serbia/data/ and writes
countries/serbia/data/canonical/<slug>/{meta.json, stations.csv, votes.csv[, features.csv]}
in the contract defined by analysis/universal/schema.py (see docs/architecture.md).

Source formats handled
  rik      RIK/izborna-analiza results.csv (one row per biracko mesto, lista_N columns)
           + contestants.csv + meta.json + arrival_proxy.csv
  sage     SAGE results_wide.csv (no turnout / invalid / ballots / arrival times)
  live     rik_scraper archive.sqlite3 (one shard) or merge-shards night.sqlite;
           arrival_ts_utc = earliest first_seen_utc (our own first-seen timestamp)

station_id = "<sifra_opstine>/<bm_broj>" (same key as rik_scraper and the
historical alignment files, so prior-election features join on it).

Usage (from the workspace root):
    python countries/serbia/scripts/adapt_canonical.py                     # core rounds
    python countries/serbia/scripts/adapt_canonical.py --round 2023_parliamentary --overwrite
    python countries/serbia/scripts/adapt_canonical.py --round all
    python countries/serbia/scripts/adapt_canonical.py --from-live countries/serbia/data/live/night_r1.sqlite \
        --election-id 824732 --slug 2026_presidential_r1_live
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

COUNTRY_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = COUNTRY_ROOT.parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _p in (WORKSPACE, SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from analysis.universal.schema import Election, format_ts, load_election, write_election  # noqa: E402
from analysis.universal.clustering import prior_share_features  # noqa: E402
from rik_scraper.docs import earliest_upload_utc  # noqa: E402

HIST = COUNTRY_ROOT / "data" / "historical"
CANON = COUNTRY_ROOT / "data" / "canonical"
BELGRADE = ZoneInfo("Europe/Belgrade")
UNIT_LABEL = "biracko_mesto"
# Serbian arrival sources -> generic analysis.universal.schema values (detail kept in meta.arrival_source_detail)
ARRIVAL_GENERIC = {"rik_vreme_unosa": "official_entry_time", "rg2_upload_proxy": "document_upload_proxy"}

# slug -> how to build it. prior = slug whose station-level shares become features.csv
ROUNDS: dict[str, dict] = {
    "2022_presidential_r1": dict(fmt="rik", election_id="42732", election_type="presidential", round=1,
                                 arrival="rg2_upload_proxy", prior="2020_parliamentary"),
    "2023_parliamentary": dict(fmt="rik", election_id="341140", election_type="parliamentary", round=1,
                               arrival="rik_vreme_unosa", prior="2022_presidential_r1"),
    "2026_parliamentary": dict(fmt="rik", election_id="680072", election_type="parliamentary", round=1,
                               arrival="rg2_upload_proxy", prior="2023_parliamentary"),
    "2023_provincial_vojvodina": dict(fmt="rik", election_id="", election_type="provincial", round=1,
                                      arrival="rg2_upload_proxy"),
    "2024_local_belgrade": dict(fmt="rik", election_id="", election_type="local", round=1, arrival="rg2_upload_proxy"),
    "2022_parliamentary": dict(fmt="sage", election_id="", election_type="parliamentary", round=1, date="2022-04-03"),
    "2020_parliamentary": dict(fmt="sage", election_id="", election_type="parliamentary", round=1, date="2020-06-21"),
    "2017_presidential": dict(fmt="sage", election_id="", election_type="presidential", round=1, date="2017-04-02"),
    "2016_parliamentary": dict(fmt="sage", election_id="", election_type="parliamentary", round=1, date="2016-04-24"),
    "2014_parliamentary": dict(fmt="sage", election_id="", election_type="parliamentary", round=1, date="2014-03-16"),
    "2012_parliamentary": dict(fmt="sage", election_id="", election_type="parliamentary", round=1, date="2012-05-06"),
    "2012_presidential_r1": dict(fmt="sage", election_id="", election_type="presidential", round=1, date="2012-05-06"),
    "2012_presidential_r2": dict(fmt="sage", election_id="", election_type="presidential", round=2, date="2012-05-20"),
}
CORE = ("2020_parliamentary", "2022_presidential_r1", "2023_parliamentary", "2026_parliamentary")

# Ballot order for live rounds whose contestants.csv does not exist yet.
LIVE_CONTESTANTS: dict[str, list[str]] = {
    "824732": ["Bogoljub Karić", "Ivica Dačić", "Radomir Saičić"],  # 2026 presidential, RIK ballot order
}


def local_to_utc(value: str | None) -> datetime | None:
    """'2026-10-26T01:23' / '2023-12-18 02:58:00' (Europe/Belgrade wall clock) -> aware UTC."""
    v = (value or "").strip()
    if not v:
        return None
    dt = datetime.fromisoformat(v.replace(" ", "T"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BELGRADE)
    return dt.astimezone(timezone.utc)


def _iso_utc(value: str | None) -> datetime | None:
    v = (value or "").strip()
    if not v:
        return None
    return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc)


def _int(v) -> int | None:
    v = "" if v is None else str(v).strip()
    return int(float(v)) if v else None


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def key(sifra_opstine, bm_broj) -> str:
    return f"{str(sifra_opstine).strip()}/{str(bm_broj).strip()}"


def _contestants_rik(rows: list[dict]) -> list[tuple[str, dict]]:
    out = []
    for r in rows:
        cid = str(r.get("ballot_order") or r["column"].split("_")[-1])
        out.append((r["column"], {"id": cid, "name": r.get("name") or r["column"],
                                  "short_name": r.get("short") or r.get("name") or r["column"],
                                  "group": "minority" if str(r.get("minority")).lower() == "true" else ""}))
    return out


def _contestants_sage(rows: list[dict]) -> list[tuple[str, dict]]:
    return [(r["column"], {"id": str(r.get("order_in_file") or r["column"].split("_")[-1]),
                           "name": r.get("name") or r["column"],
                           "short_name": r.get("name_en") or r.get("name") or r["column"], "group": ""})
            for r in rows]


_DISTRICTS: tuple[dict, dict] | None = None


def district_lookup() -> tuple[dict, dict]:
    """sifra_opstine -> (okrug code, okrug name) and okrug name -> code, from the rounds that carry districts."""
    global _DISTRICTS
    if _DISTRICTS is None:
        by_mun, by_name = {}, {}
        for slug in ("2026_parliamentary", "2022_presidential_r1"):
            f = HIST / slug / "results.csv"
            if not f.is_file():
                continue
            for r in _read(f):
                code, name = r.get("sifra_okruga_regiona", ""), r.get("okrug_region", "")
                if "/" in code and not code.startswith("/"):
                    by_mun.setdefault(r["sifra_opstine"], (code, name))
                    by_name.setdefault(name.split("/")[-1], (code, name))
        _DISTRICTS = (by_mun, by_name)
    return _DISTRICTS


def fill_admin1(sifra_opstine: str, code: str, name: str) -> tuple[str, str, bool]:
    """2023 files give only the region (RS21) and 2022 lacks a code for Vranjska Banja: fill the okrug."""
    if code.startswith("/") or ("/" in code and code.split("/")[-1]):
        return code, name, False
    by_mun, by_name = district_lookup()
    if sifra_opstine in by_mun:
        return (*by_mun[sifra_opstine], True)
    for key_name, val in by_name.items():
        if name and (key_name.startswith(name.split()[0]) or name.split("/")[-1] == key_name):
            return (*val, True)
    return code, name, False


def build_rik(slug: str, spec: dict) -> tuple[dict, list[dict], list[tuple[str, str, int]], dict]:
    src = HIST / slug
    hmeta = json.loads((src / "meta.json").read_text(encoding="utf-8"))
    cmap = _contestants_rik(_read(src / "contestants.csv"))
    proxy = {}
    if (src / "arrival_proxy.csv").is_file():
        for r in _read(src / "arrival_proxy.csv"):
            proxy[r["station_key"]] = r
    stations, votes = [], []
    n_admin1_filled = 0
    n_by = {"rik_vreme_unosa": 0, "rg2_upload_proxy": 0, "rg2_uniqid_seconds": 0, "none": 0}
    for r in _read(src / "results.csv"):
        sid = key(r["sifra_opstine"], r["bm_broj"])
        p = proxy.get(sid, {})
        proxy_ts = local_to_utc(p.get("minutes_rg2_first_upload_local"))
        ts = None
        if spec["arrival"] == "rik_vreme_unosa":
            ts = local_to_utc(r.get("vreme_unosa_rezultata"))
            if ts is not None:
                n_by["rik_vreme_unosa"] += 1
        if ts is None and proxy_ts is not None:
            ts = proxy_ts
            # second-level refinement from the RG-2 link uniqid when it falls in the same minute
            fine = _iso_utc(earliest_upload_utc(r.get("zapisnik_link")))
            if fine is not None and abs((fine - proxy_ts).total_seconds()) < 60:
                ts = fine
                n_by["rg2_uniqid_seconds"] += 1
            else:
                n_by["rg2_upload_proxy"] += 1
        if ts is None:
            n_by["none"] += 1
        a1_code, a1_name, filled = fill_admin1(r["sifra_opstine"], r.get("sifra_okruga_regiona", ""),
                                               r.get("okrug_region", ""))
        n_admin1_filled += filled
        stations.append({
            "station_id": sid, "admin1_code": a1_code, "admin1_name": a1_name,
            "admin2_code": r["sifra_opstine"], "admin2_name": r.get("opstina", ""), "station_name": r.get("bm_naziv", ""),
            "registered": _int(r.get("upisani_biraci")), "turnout": _int(r.get("glasali_biraci")),
            "ballots_in_box": _int(r.get("listici_u_kutiji")), "valid_votes": _int(r.get("vazeci_glasovi")),
            "invalid_votes": _int(r.get("nevazeci_listici")), "arrival_ts_utc": ts,
        })
        for col, c in cmap:
            v = _int(r.get(col))
            if v is not None:
                votes.append((sid, c["id"], v))
    meta = {
        "country": "RS", "country_name": "Serbia", "election_id": spec["election_id"], "election_slug": slug,
        "election_type": spec["election_type"], "date": hmeta.get("date"), "round": spec["round"],
        "unit_label": UNIT_LABEL, "contestants": [c for _, c in cmap], "arrival_source": ARRIVAL_GENERIC[spec["arrival"]],
        "arrival_source_detail": spec["arrival"],
        "admin1_label": "okrug_region (region/upravni okrug)", "admin2_label": "opstina",
        "admin1_filled_from_other_rounds": n_admin1_filled, "station_id_rule": "sifra_opstine/bm_broj",
        "source": {"format": "rik_results_csv", "path": f"countries/serbia/data/historical/{slug}/results.csv",
                   "title": hmeta.get("title_en") or hmeta.get("title")},
        "arrival_notes": {
            "counts": n_by,
            "rule": ("vreme_unosa_rezultata (Belgrade time) where present; else RG-2 first upload minute from "
                     "arrival_proxy.csv, refined to the second by the RG-2 link uniqid when within the same minute"),
        },
    }
    return meta, stations, votes, n_by


def build_sage(slug: str, spec: dict):
    src = HIST / slug
    cmap = _contestants_sage(_read(src / "contestants.csv"))
    stations, votes = [], []
    for r in _read(src / "results_wide.csv"):
        sid = r["station_key"]
        stations.append({
            "station_id": sid, "admin1_code": r.get("district_code", ""), "admin1_name": r.get("district", ""),
            "admin2_code": r.get("sifra_opstine", ""), "admin2_name": r.get("municipality", ""),
            "station_name": r.get("station_name_or_address", ""), "registered": _int(r.get("upisani_biraci")),
            "turnout": None, "ballots_in_box": None, "valid_votes": _int(r.get("vazeci_glasovi")),
            "invalid_votes": None, "arrival_ts_utc": None,
        })
        for col, c in cmap:
            v = _int(r.get(col))
            if v is not None:
                votes.append((sid, c["id"], v))
    meta = {
        "country": "RS", "country_name": "Serbia", "election_id": spec["election_id"], "election_slug": slug,
        "election_type": spec["election_type"], "date": spec["date"], "round": spec["round"],
        "unit_label": UNIT_LABEL, "contestants": [c for _, c in cmap], "arrival_source": "none",
        "admin1_label": "district", "admin2_label": "opstina", "station_id_rule": "sifra_opstine/bm_broj (SAGE station_key)",
        "source": {"format": "sage_results_wide", "path": f"countries/serbia/data/historical/{slug}/results_wide.csv",
                   "license": "SAGE (CC BY 4.0)"},
    }
    return meta, stations, votes, {}


def build_live(db: Path, election_id: str, slug: str, date: str, election_type: str, round_no: int):
    conn = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    table = "station" if "station" in tables else "stations"
    rows = conn.execute(f"SELECT * FROM {table} WHERE election_id=?", (election_id,)).fetchall()
    conn.close()
    if not rows:
        raise SystemExit(f"{db}: no stations for election {election_id}")
    stations, votes, cols = [], [], set()
    parsed = []
    for row in rows:
        data = json.loads(row["row_json"] or "{}")
        cols.update(k for k in data if k.startswith("lista_"))
        parsed.append((row, data))
    names = LIVE_CONTESTANTS.get(election_id, [])
    ordered = sorted(cols, key=lambda c: int(c.split("_")[1]))
    # drop all-zero padding columns beyond the known ballot
    used = [c for c in ordered if int(c.split("_")[1]) <= len(names) or
            any(_int(d.get(c)) for _, d in parsed)]
    contestants = [{"id": c.split("_")[1], "name": names[int(c.split("_")[1]) - 1] if int(c.split("_")[1]) <= len(names) else c,
                    "short_name": names[int(c.split("_")[1]) - 1] if int(c.split("_")[1]) <= len(names) else c,
                    "group": ""} for c in used]
    for row, d in parsed:
        sid = row["station_key"]
        has = bool(row["has_results"])
        stations.append({
            "station_id": sid, "admin1_code": d.get("sifra_okruga_regiona", ""), "admin1_name": d.get("okrug_region", ""),
            "admin2_code": d.get("sifra_opstine", ""), "admin2_name": d.get("opstina", ""), "station_name": d.get("bm_naziv", ""),
            "registered": _int(d.get("upisani_biraci")), "turnout": _int(d.get("glasali_biraci")) if has else None,
            "ballots_in_box": _int(d.get("listici_u_kutiji")) if has else None,
            "valid_votes": _int(d.get("vazeci_glasovi")) if has else None,
            "invalid_votes": _int(d.get("nevazeci_listici")) if has else None,
            "arrival_ts_utc": _iso_utc(row["first_seen_utc"]) if has else None,
        })
        if has:
            for c in used:
                v = _int(d.get(c))
                if v is not None:
                    votes.append((sid, c.split("_")[1], v))
    meta = {"country": "RS", "country_name": "Serbia", "election_id": election_id, "election_slug": slug,
            "election_type": election_type, "date": date, "round": round_no, "unit_label": UNIT_LABEL,
            "contestants": contestants, "arrival_source": "live_first_seen",
            "arrival_source_detail": "rik_scraper first_seen_utc (earliest across merged shards)",
            "admin1_label": "okrug_region", "admin2_label": "opstina", "station_id_rule": "sifra_opstine/bm_broj",
            "source": {"format": "rik_scraper_sqlite", "path": str(db), "table": table}}
    return meta, stations, votes


def adapt(slug: str, *, overwrite: bool = False, with_features: bool = True) -> Path:
    spec = ROUNDS[slug]
    meta, stations, votes, _ = (build_rik if spec["fmt"] == "rik" else build_sage)(slug, spec)
    out = CANON / slug
    write_election(out, meta, stations, votes, overwrite=overwrite)
    prior_slug = spec.get("prior")
    if with_features and prior_slug and (CANON / prior_slug / "meta.json").is_file():
        cur, prior = load_election(out), load_election(CANON / prior_slug)
        names, feats = prior_share_features(cur, prior)
        meta["features_source"] = {"prior_election": prior_slug, "join": "station_id",
                                   "stations_with_features": len(feats), "stations": len(stations)}
        write_election(out, meta, stations, votes, features=feats, feature_names=names, overwrite=True)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Serbia -> canonical ballot-box folders")
    p.add_argument("--round", nargs="+", default=["core"],
                   help=f"slugs, 'core' ({', '.join(CORE)}) or 'all' ({len(ROUNDS)} rounds)")
    p.add_argument("--overwrite", action="store_true", help="replace existing canonical files (derived data only)")
    p.add_argument("--no-features", action="store_true")
    p.add_argument("--list", action="store_true")
    p.add_argument("--from-live", type=Path, help="rik_scraper archive.sqlite3 or merge-shards night.sqlite")
    p.add_argument("--election-id", default="824732")
    p.add_argument("--slug", default="2026_presidential_r1_live")
    p.add_argument("--date", default="2026-12-27")
    p.add_argument("--election-type", default="presidential")
    p.add_argument("--live-round", type=int, default=1)
    a = p.parse_args(argv)
    if a.list:
        for s, spec in ROUNDS.items():
            print(f"{s:28} {spec['fmt']:5} prior={spec.get('prior', '-')}")
        return 0
    if a.from_live:
        meta, st, vt = build_live(a.from_live, a.election_id, a.slug, a.date, a.election_type, a.live_round)
        out = write_election(CANON / a.slug, meta, st, vt, overwrite=a.overwrite)
        print(f"wrote {out} ({len(st)} stations, {sum(1 for s in st if s['arrival_ts_utc'])} with results)")
        return 0
    slugs: list[str] = []
    for r in a.round:
        slugs += list(CORE) if r == "core" else (list(ROUNDS) if r == "all" else [r])
    # priors first so features can be joined
    slugs = list(dict.fromkeys(slugs))
    slugs.sort(key=lambda s: ROUNDS[s].get("date") or json.loads((HIST / s / "meta.json").read_text(encoding="utf-8"))["date"])
    for s in slugs:
        if s not in ROUNDS:
            print(f"unknown round {s}; see --list", file=sys.stderr)
            return 2
        try:
            out = adapt(s, overwrite=a.overwrite, with_features=not a.no_features)
        except FileExistsError as exc:
            print(f"skip {s}: {exc}", file=sys.stderr)
            continue
        e = load_election(out)
        n_arr = sum(1 for x in e.stations if x["arrival_ts_utc"])
        print(f"wrote {out.relative_to(WORKSPACE)}: {len(e.stations):,} stations, {len(e.contestant_ids)} contestants, "
              f"{n_arr:,} with arrival, features={len(e.feature_names)} "
              f"({len(e.features):,} stations)  arrival={e.meta['arrival_source']} {e.meta.get('arrival_notes', {}).get('counts', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

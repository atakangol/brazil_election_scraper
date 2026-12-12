"""Command line: python -m rik_scraper {run,status,merge-shards,list-rounds}.

Same mental model as brazil_election_scraper (python -m tse_scraper):

    python -m rik_scraper run                          # one machine, data/live/data_r1
    python -m rik_scraper run --shard 0/3 --node-id A  # data/live/data_r1_shard0of3
    python -m rik_scraper run --shard 1/3 --node-id B
    python -m rik_scraper run --shard 2/3 --node-id C
    python -m rik_scraper merge-shards night.sqlite "data/live/data_r1_shard*of3"
"""

from __future__ import annotations

import argparse
import json
import signal
import socket
import sys
import time
from pathlib import Path

from rik_scraper import __version__
from rik_scraper.archive import DB_FILENAME, LayoutMismatch, LiveArchive, PollConfig
from rik_scraper.merge import MergeError, merge_shards, resolve_db_inputs
from rik_scraper.rikhttp import list_rounds
from rik_scraper.sharding import (
    ShardFilter,
    default_data_dir_name,
    next_slot,
    parse_shard_spec,
    phase_offset,
)

# RIK round ids. Round 2 (runoff, 10 Jan 2027) is created by RIK only if no
# candidate passes 50%; find it with "list-rounds" and pass --election-id.
ROUND_ELECTION_IDS: dict[int, str | None] = {1: "824732", 2: None}
MIN_OPEN_ENDED_INTERVAL_S = 5.0


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def configure_stdio() -> None:
    """Ask the console for UTF-8 so Windows cp1252 does not crash on Cyrillic."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m rik_scraper", description="Serbia RIK live polling-station scraper")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="Poll the RIK CSV export and log first-seen arrival times")
    run.add_argument("--round", type=int, choices=(1, 2), default=1, help="1 = 27 Dec 2026, 2 = runoff 10 Jan 2027")
    run.add_argument("--election-id", default=None, help="RIK round id (default: 824732 for round 1)")
    run.add_argument("--shard", default="0/1",
                     help="K/N (0-indexed) or K1,K2/N. Staggers the poll phase by (K/N)*interval and "
                          "assigns per-station document checks by crc32(station_key) %% N")
    run.add_argument("--node-id", default=None, help="Name of this machine in merged output (default: hostname)")
    run.add_argument("--data-dir", type=Path, default=None,
                     help="Output folder (default: data/live/data_r<round> or data/live/data_r<round>_shard<K>of<N>)")
    run.add_argument("--interval", type=float, default=30.0, help="Seconds between this node's polls (default 30)")
    run.add_argument("--cycles", type=int, default=0, help="Number of polls; 0 = until Ctrl+C")
    run.add_argument("--timeout", type=float, default=60.0, help="HTTP timeout in seconds")
    run.add_argument("--no-align", action="store_true",
                     help="Start at once instead of waiting for this shard's wall-clock slot")
    run.add_argument("--hash-links", action="store_true", help="Include document-link columns in the row hash")
    run.add_argument("--no-save-raw", action="store_true", help="Do not keep raw CSV snapshots")
    run.add_argument("--check-docs", action="store_true",
                     help="HEAD the RG-2 PDF of each station this shard owns (size, Last-Modified)")
    run.add_argument("--doc-budget", type=int, default=40, help="Max document HEADs per poll (default 40)")
    run.add_argument("--force-layout", action="store_true",
                     help="Run even if the folder was created for another election/shard/node")

    st = sub.add_parser("status", help="Summarise a data folder")
    st.add_argument("data_dir", type=Path, nargs="?", default=None, help="Data folder (default: data/live/data_r1)")
    st.add_argument("--round", type=int, choices=(1, 2), default=1)

    mg = sub.add_parser("merge-shards", help="Merge shard folders read-only into a new night.sqlite")
    mg.add_argument("out", type=Path, help="Output SQLite path (must not exist)")
    mg.add_argument("inputs", nargs="+", help="Shard data folders or archive.sqlite3 files; globs are expanded")
    mg.add_argument("--election-id", default=None, help="Refuse inputs from another election")

    sub.add_parser("list-rounds", help="Print the rounds RIK lists per election type (find the runoff id)")
    return p


def _resolve_eid(args) -> str:
    eid = args.election_id or ROUND_ELECTION_IDS.get(args.round)
    if not eid:
        raise SystemExit(
            f"error: no election id known for round {args.round}. Run 'python -m rik_scraper list-rounds' "
            "and pass --election-id."
        )
    return str(eid)


def cmd_run(args, *, fetcher=None, sleeper=time.sleep, now=time.time) -> int:
    try:
        ids, n = parse_shard_spec(args.shard)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.interval <= 0 or (args.interval < MIN_OPEN_ENDED_INTERVAL_S and not args.cycles):
        print(f"error: refusing interval < {MIN_OPEN_ENDED_INTERVAL_S:g} s for an open-ended run", file=sys.stderr)
        return 2
    eid = _resolve_eid(args)
    shard = ShardFilter(frozenset(ids), n)
    data_dir = args.data_dir or (repo_root() / "data" / "live" / default_data_dir_name(args.round, ids, n))
    cfg = PollConfig(
        election_id=eid, data_dir=data_dir, shard=shard, node_id=args.node_id or socket.gethostname(),
        round_no=args.round, hash_links=args.hash_links, save_raw=not args.no_save_raw, timeout=args.timeout,
        check_docs=args.check_docs, doc_budget=args.doc_budget,
    )
    kwargs = {"force_layout": args.force_layout}
    if fetcher is not None:
        kwargs["fetcher"] = fetcher
    try:
        archive = LiveArchive(cfg, **kwargs)
    except LayoutMismatch as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    phase = phase_offset(ids, n, args.interval)
    print(json.dumps({"start": {"election_id": eid, "node_id": cfg.node_id, "shard": shard.spec,
                                "phase_s": round(phase, 3), "interval_s": args.interval,
                                "data_dir": str(data_dir)}}, ensure_ascii=False), flush=True)
    stop = {"flag": False}
    try:
        signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__("flag", True))
    except (ValueError, AttributeError):  # not in main thread / platform without SIGTERM
        pass
    polls = errors = 0
    try:
        while not stop["flag"]:
            if not args.no_align:
                wait = next_slot(now(), args.interval, phase) - now()
                while wait > 0 and not stop["flag"]:
                    sleeper(min(1.0, wait))
                    wait -= 1.0
            start = now()
            rec = archive.poll_once()
            polls += 1
            errors += rec.get("outcome") == "error"
            print(json.dumps({k: rec.get(k) for k in ("poll_id", "polled_at_utc", "http_status", "outcome", "bytes",
                                                      "rows", "counted", "new_stations", "changed_stations",
                                                      "docs_checked", "elapsed_s", "error")}, ensure_ascii=False),
                  flush=True)
            if args.cycles and polls >= args.cycles:
                break
            if args.no_align:
                wait = args.interval - (now() - start)
                while wait > 0 and not stop["flag"]:
                    sleeper(min(1.0, wait))
                    wait -= 1.0
            else:
                sleeper(0.001)  # step past the current slot
    except KeyboardInterrupt:
        pass
    print(json.dumps({"summary": {**archive.summary(), "polls_this_run": polls, "errors_this_run": errors}},
                     ensure_ascii=False), flush=True)
    archive.close()
    return 0 if errors == 0 else 1


def cmd_status(args) -> int:
    from rik_scraper.merge import open_ro

    data_dir = args.data_dir or (repo_root() / "data" / "live" / f"data_r{args.round}")
    db = Path(data_dir) / DB_FILENAME if Path(data_dir).is_dir() else Path(data_dir)
    if not db.is_file():
        print(f"error: no database at {db}", file=sys.stderr)
        return 2
    conn = open_ro(db)
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    n, seen, ch, docs = conn.execute(
        "SELECT COUNT(*), SUM(first_seen_utc IS NOT NULL), SUM(change_count), SUM(doc_url IS NOT NULL) FROM stations"
    ).fetchone()
    last = conn.execute("SELECT polled_at_utc, outcome, http_status FROM polls ORDER BY poll_id DESC LIMIT 1").fetchone()
    outcomes = dict(conn.execute("SELECT outcome, COUNT(*) FROM polls GROUP BY outcome").fetchall())
    conn.close()
    print(json.dumps({"db": str(db), "meta": meta, "stations": n, "with_results": seen or 0, "row_changes": ch or 0,
                      "with_docs": docs or 0, "poll_outcomes": outcomes, "last_poll": last}, ensure_ascii=False, indent=1))
    return 0


def cmd_merge(args) -> int:
    try:
        inputs = resolve_db_inputs(args.inputs)
        rep = merge_shards(args.out, inputs, election_id=args.election_id)
    except (FileNotFoundError, MergeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"merged {len(rep.inputs)} inputs -> {rep.out}")
    for i in rep.inputs:
        print(f"  {i['node_id']:<12} shard {i['shard_spec']:<6} polls={i['polls']:<6} stations={i['stations']:<6} {i['path']}")
    print(f"stations={rep.stations} with_results={rep.with_results} first_seen_by_node={rep.first_seen_by_node} "
          f"median_arrival_window_s={rep.median_window_s}")
    return 0


def cmd_list_rounds(_args) -> int:
    for etype, rounds in list_rounds().items():
        print(f"type {etype}: " + ", ".join(f"{k}={v}" for k, v in rounds.items()))
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "merge-shards":
        return cmd_merge(args)
    if args.cmd == "list-rounds":
        return cmd_list_rounds(args)
    return 2

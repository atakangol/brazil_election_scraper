"""Build analysis/night.sqlite from the election-night archives.

The archives are opened read-only. Nothing under the archive root is written,
moved, or checkpointed. The output is a new database with:

- ``section`` / ``section_vote``: one row per arrived ballot (and per candidate),
  round-2 duplicates collapsed to the earliest discovery, every clock in UTC.
  ``local_download_utc`` is the earliest download of that ballot on any machine.
- ``final``: national totals per round from the latest revision of every section.
- ``cumulative`` / ``cumulative_vote``: running totals minute by minute, replayed
  on each usable clock.
- ``call``: the earliest minute the outcome stuck, and the earliest minute it was
  mathematically locked.

Usage::

    python -m analysis.build_night
    python -m analysis.build_night --stage replay   # rebuild replay + calls only
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tse_scraper.tail import BRASILIA, parse_da_ha
from tse_scraper.timeutil import iso_sort_key, parse_iso

DEFAULT_ROOT = Path(r"E:\Brazilelection data")
DEFAULT_OUT = Path(__file__).resolve().parent / "night.sqlite"


@dataclass(frozen=True)
class Source:
    round: int
    relpath: str
    fallback_node: str


SOURCES: tuple[Source, ...] = (
    Source(1, "archive.sqlite3", "r1"),
    Source(2, r"data_r2_shard0of6\data_r2_shard0of6\archive.sqlite3", "001"),
    Source(2, r"brazil_results\archive.sqlite3", "Adiniz"),
    Source(2, r"data_r2_shard2of3\archive.sqlite3", "Alp"),
)

# Polls close at 17:00 Brasília on both election days.
POLLS_CLOSE: dict[int, datetime] = {
    1: datetime(2026, 10, 4, 17, 0, tzinfo=BRASILIA),
    2: datetime(2026, 10, 25, 17, 0, tzinfo=BRASILIA),
}

CLOCK_COLUMNS: dict[str, str] = {
    "receipt": "tse_receipt_utc",
    "avail": "tse_avail_utc",
    "download": "local_download_utc",
}
UNUSABLE_CLOCKS: dict[tuple[int, str], str] = {
    (1, "download"): (
        "Round-1 ballots were downloaded on 24-25 October, not on election night."
    ),
    (1, "avail"): (
        "Round-1 ready times come from the 24 October state lists, which carry the "
        "last republication: all of PI, SC and RO show 14-16 October."
    ),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS source (
    round INTEGER NOT NULL,
    path TEXT NOT NULL,
    node_id TEXT NOT NULL,
    rows_read INTEGER NOT NULL,
    PRIMARY KEY (round, path)
);

CREATE TABLE IF NOT EXISTS section (
    round INTEGER NOT NULL,
    uf TEXT NOT NULL,
    municipality_code TEXT NOT NULL,
    zone TEXT NOT NULL,
    section TEXT NOT NULL,
    bu_hash TEXT NOT NULL,
    revision INTEGER NOT NULL,
    node_id TEXT NOT NULL,
    role TEXT NOT NULL,
    copies INTEGER NOT NULL,
    tse_receipt_utc TEXT,
    tse_avail_utc TEXT,
    local_discovery_utc TEXT,
    local_download_utc TEXT,
    registered INTEGER,
    valid INTEGER,
    blank INTEGER,
    null_votes INTEGER,
    has_votes INTEGER NOT NULL,
    parse_error TEXT,
    PRIMARY KEY (round, uf, municipality_code, zone, section, bu_hash)
);

CREATE TABLE IF NOT EXISTS section_vote (
    round INTEGER NOT NULL,
    uf TEXT NOT NULL,
    municipality_code TEXT NOT NULL,
    zone TEXT NOT NULL,
    section TEXT NOT NULL,
    bu_hash TEXT NOT NULL,
    candidate TEXT NOT NULL,
    votes INTEGER NOT NULL,
    PRIMARY KEY (round, uf, municipality_code, zone, section, bu_hash, candidate)
);
"""

REPLAY_SCHEMA = """
DROP TABLE IF EXISTS final;
DROP TABLE IF EXISTS cumulative;
DROP TABLE IF EXISTS cumulative_vote;
DROP TABLE IF EXISTS call;

CREATE TABLE final (
    round INTEGER NOT NULL,
    candidate TEXT NOT NULL,
    votes INTEGER NOT NULL,
    share REAL NOT NULL,
    rank INTEGER NOT NULL,
    PRIMARY KEY (round, candidate)
);

CREATE TABLE cumulative (
    round INTEGER NOT NULL,
    clock TEXT NOT NULL,
    minute_utc TEXT NOT NULL,
    minutes_after_close INTEGER NOT NULL,
    sections_in INTEGER NOT NULL,
    registered_in INTEGER NOT NULL,
    registered_out INTEGER NOT NULL,
    valid INTEGER NOT NULL,
    blank INTEGER NOT NULL,
    null_votes INTEGER NOT NULL,
    leader TEXT,
    leader_votes INTEGER,
    second TEXT,
    second_votes INTEGER,
    third TEXT,
    third_votes INTEGER,
    leader_share REAL,
    lead_locked INTEGER NOT NULL,
    top_two_locked INTEGER NOT NULL,
    majority_locked INTEGER NOT NULL,
    PRIMARY KEY (round, clock, minute_utc)
);

CREATE TABLE cumulative_vote (
    round INTEGER NOT NULL,
    clock TEXT NOT NULL,
    minute_utc TEXT NOT NULL,
    candidate TEXT NOT NULL,
    votes INTEGER NOT NULL,
    PRIMARY KEY (round, clock, minute_utc, candidate)
);

CREATE TABLE call (
    round INTEGER NOT NULL,
    clock TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT,
    lead_sticks_utc TEXT,
    lead_sticks_brasilia TEXT,
    lead_sticks_after_close_min INTEGER,
    lead_sticks_sections_in INTEGER,
    lead_sticks_registered_pct REAL,
    lock_utc TEXT,
    lock_brasilia TEXT,
    lock_after_close_min INTEGER,
    lock_sections_in INTEGER,
    lock_registered_pct REAL,
    undated_sections INTEGER,
    note TEXT,
    PRIMARY KEY (round, clock, question)
);
"""


def log(*args: object) -> None:
    print(*args, flush=True)


def open_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)


def _utc_text(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def tse_to_utc(value: str | None) -> str | None:
    """TSE stamps are ``dd/mm/yyyy hh:mm:ss`` in Brasília."""
    if not value or " " not in value.strip():
        return None
    da, ha = value.strip().split(" ", 1)
    return _utc_text(parse_da_ha(da, ha))


def local_to_utc(value: str | None) -> str | None:
    return _utc_text(parse_iso(value))


def split_votes(votes_json: str | None) -> dict[str, int] | None:
    """Nominal votes per candidate code; party-label votes are not valid for president."""
    if not votes_json:
        return None
    payload = json.loads(votes_json)
    candidates = payload.get("candidates") or {}
    return {
        str(code): int(votes)
        for code, votes in candidates.items()
        if not str(code).startswith("legenda:")
    }


# ---------------------------------------------------------------------------
# Stage 1: sections
# ---------------------------------------------------------------------------


def read_source(root: Path, src: Source) -> tuple[str, list[tuple]]:
    path = root / src.relpath
    disk = open_readonly(path)
    conn = sqlite3.connect(":memory:")
    try:
        # A table scan on the archive drive is random I/O and crawls; the backup
        # API reads pages in file order, so pull the whole database into RAM first.
        disk.backup(conn)
    finally:
        disk.close()
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        node = meta.get("node_id") or src.fallback_node
        cols = {r[1] for r in conn.execute("PRAGMA table_info(bu_results)")}
        role = "COALESCE(role, 'owned')" if "role" in cols else "'owned'"
        rows = conn.execute(
            f"""
            SELECT uf, municipality_code, zone, section, bu_hash,
                   tse_receipt_time, tse_avail_time,
                   local_discovery_time, local_download_time,
                   votes_json, votes_blank, votes_null, total_registered,
                   parse_error, {role}
            FROM bu_results
            """
        ).fetchall()
    finally:
        conn.close()
    return node, rows


def build_sections(root: Path, out: Path) -> None:
    building = out.with_name(out.name + ".building")
    for path in (out, building):
        if path.exists():
            raise SystemExit(f"{path} already exists. Pass --out with a new name.")
    out.parent.mkdir(parents=True, exist_ok=True)
    dst = sqlite3.connect(building)
    dst.executescript(SCHEMA)

    for rnd in sorted({s.round for s in SOURCES}):
        best: dict[tuple, tuple] = {}
        copies: dict[tuple, int] = defaultdict(int)
        first_download: dict[tuple, str | None] = {}
        for src in (s for s in SOURCES if s.round == rnd):
            log(f"Reading round {rnd}: {root / src.relpath}")
            node, rows = read_source(root, src)
            log(f"  {len(rows):,} ballots from node {node}")
            dst.execute(
                "INSERT INTO source VALUES (?, ?, ?, ?)",
                (rnd, str(root / src.relpath), node, len(rows)),
            )
            for row in rows:
                key = row[:5]
                copies[key] += 1
                if key not in first_download or (
                    iso_sort_key(row[8]) < iso_sort_key(first_download[key])
                ):
                    first_download[key] = row[8]
                held = best.get(key)
                if held is None or iso_sort_key(row[7]) < iso_sort_key(held[0][7]):
                    best[key] = (row, node)

        by_section: dict[tuple, list[tuple]] = defaultdict(list)
        for key, (row, node) in best.items():
            by_section[key[:4]].append((row, node))

        section_rows = []
        vote_rows = []
        for sec_key, versions in by_section.items():
            versions.sort(key=lambda item: iso_sort_key(item[0][7]))
            for revision, (row, node) in enumerate(versions):
                (uf, mun, zone, sec, bu_hash, receipt, avail, discovery, download,
                 votes_json, blank, null, registered, parse_error, role) = row
                votes = split_votes(votes_json)
                section_rows.append((
                    rnd, uf, mun, zone, sec, bu_hash, revision, node, role,
                    copies[row[:5]],
                    tse_to_utc(receipt), tse_to_utc(avail),
                    local_to_utc(discovery), local_to_utc(first_download[row[:5]]),
                    registered,
                    sum(votes.values()) if votes is not None else None,
                    blank, null,
                    1 if votes is not None else 0,
                    parse_error,
                ))
                for candidate, n in (votes or {}).items():
                    vote_rows.append((rnd, uf, mun, zone, sec, bu_hash, candidate, n))

        dst.executemany(
            f"INSERT INTO section VALUES ({','.join('?' * 20)})", section_rows
        )
        dst.executemany(
            "INSERT INTO section_vote VALUES (?, ?, ?, ?, ?, ?, ?, ?)", vote_rows
        )
        dst.commit()
        revisions = sum(1 for v in by_section.values() if len(v) > 1)
        dups = sum(c - 1 for c in copies.values())
        log(
            f"Round {rnd}: {len(by_section):,} sections, {len(section_rows):,} ballots, "
            f"{revisions:,} with revisions, {dups:,} duplicate copies collapsed"
        )
    dst.close()
    building.rename(out)


# ---------------------------------------------------------------------------
# Stage 2: replay
# ---------------------------------------------------------------------------


@dataclass
class Ballot:
    section: tuple
    clock: str | None
    registered: int
    blank: int
    null_votes: int
    votes: dict[str, int]


def load_ballots(conn: sqlite3.Connection, rnd: int, clock_col: str) -> list[Ballot]:
    votes: dict[tuple, dict[str, int]] = defaultdict(dict)
    for uf, mun, zone, sec, bu_hash, candidate, n in conn.execute(
        """
        SELECT uf, municipality_code, zone, section, bu_hash, candidate, votes
        FROM section_vote WHERE round = ?
        """,
        (rnd,),
    ):
        votes[(uf, mun, zone, sec, bu_hash)][candidate] = n
    ballots = []
    for uf, mun, zone, sec, bu_hash, clock, registered, blank, null in conn.execute(
        f"""
        SELECT uf, municipality_code, zone, section, bu_hash, {clock_col},
               COALESCE(registered, 0), COALESCE(blank, 0), COALESCE(null_votes, 0)
        FROM section WHERE round = ?
        ORDER BY revision
        """,
        (rnd,),
    ):
        ballots.append(Ballot(
            section=(uf, mun, zone, sec),
            clock=clock,
            registered=registered,
            blank=blank,
            null_votes=null,
            votes=votes.get((uf, mun, zone, sec, bu_hash), {}),
        ))
    return ballots


def ranked(totals: dict[str, int]) -> list[tuple[str, int]]:
    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))


def final_totals(ballots: list[Ballot]) -> tuple[dict[str, int], int, int]:
    """Latest revision of every section, regardless of clock."""
    latest: dict[tuple, Ballot] = {}
    for b in ballots:
        latest[b.section] = b
    totals: dict[str, int] = defaultdict(int)
    registered = 0
    for b in latest.values():
        registered += b.registered
        for cand, n in b.votes.items():
            totals[cand] += n
    return dict(totals), registered, len(latest)


def replay(
    ballots: list[Ballot], rnd: int, clock: str, total_registered: int
) -> tuple[list[tuple], list[tuple], int]:
    """Cumulative state at the end of every minute with at least one arrival.

    A later hash for a section replaces the earlier one at its own minute.
    Ballots without this clock never arrive, so they stay in ``registered_out``.
    """
    dated = sorted((b for b in ballots if b.clock), key=lambda b: b.clock)
    undated = len(ballots) - len(dated)
    close = POLLS_CLOSE[rnd]

    current: dict[tuple, Ballot] = {}
    totals: dict[str, int] = defaultdict(int)
    registered_in = blank = null = 0
    rows: list[tuple] = []
    vote_rows: list[tuple] = []

    def emit(minute: str) -> None:
        order = ranked(totals)
        valid = sum(totals.values())
        out = max(total_registered - registered_in, 0)
        (l, lv), (s, sv), (t, tv) = (order + [(None, 0)] * 3)[:3]
        moment = datetime.strptime(minute, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
        rows.append((
            rnd, clock, minute,
            int((moment - close).total_seconds() // 60),
            len(current), registered_in, out, valid, blank, null,
            l, lv, s, sv, t, tv,
            (lv / valid) if valid else None,
            int(l is not None and lv - sv > out),
            int(s is not None and sv - tv > out),
            int(l is not None and 2 * lv > valid + out),
        ))
        vote_rows.extend((rnd, clock, minute, c, n) for c, n in totals.items())

    minute = None
    for b in dated:
        this_minute = b.clock[:16] + "Z"
        if minute is not None and this_minute != minute:
            emit(minute)
        minute = this_minute
        old = current.get(b.section)
        if old is not None:
            registered_in -= old.registered
            blank -= old.blank
            null -= old.null_votes
            for cand, n in old.votes.items():
                totals[cand] -= n
        current[b.section] = b
        registered_in += b.registered
        blank += b.blank
        null += b.null_votes
        for cand, n in b.votes.items():
            totals[cand] += n
    if minute is not None:
        emit(minute)
    return rows, vote_rows, undated


def build_replay(out: Path) -> None:
    conn = sqlite3.connect(out)
    conn.executescript(REPLAY_SCHEMA)
    rounds = [r[0] for r in conn.execute("SELECT DISTINCT round FROM section ORDER BY 1")]
    for rnd in rounds:
        for clock, col in CLOCK_COLUMNS.items():
            if (rnd, clock) in UNUSABLE_CLOCKS:
                continue
            ballots = load_ballots(conn, rnd, col)
            if clock == "receipt":
                totals, _, _ = final_totals(ballots)
                valid = sum(totals.values())
                conn.executemany(
                    "INSERT INTO final VALUES (?, ?, ?, ?, ?)",
                    [
                        (rnd, cand, n, n / valid if valid else 0.0, i + 1)
                        for i, (cand, n) in enumerate(ranked(totals))
                    ],
                )
            _, total_registered, _ = final_totals(ballots)
            rows, vote_rows, undated = replay(ballots, rnd, clock, total_registered)
            conn.executemany(
                f"INSERT INTO cumulative VALUES ({','.join('?' * 20)})", rows
            )
            conn.executemany(
                "INSERT INTO cumulative_vote VALUES (?, ?, ?, ?, ?)", vote_rows
            )
            conn.commit()
            log(
                f"Round {rnd} on {clock}: {len(rows):,} minutes, "
                f"{undated:,} ballots without this clock"
            )
    conn.close()


# ---------------------------------------------------------------------------
# Stage 3: calls
# ---------------------------------------------------------------------------


def first_stable(flags: list[bool]) -> int | None:
    """Index from which every later flag is true."""
    start = None
    for i, ok in enumerate(flags):
        if ok:
            if start is None:
                start = i
        else:
            start = None
    return start


def _brasilia(minute_utc: str) -> str:
    moment = datetime.strptime(minute_utc, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
    return moment.astimezone(BRASILIA).strftime("%Y-%m-%d %H:%M")


def _point(rows: list[sqlite3.Row], idx: int | None, total_registered: int) -> tuple:
    if idx is None:
        return (None,) * 5
    r = rows[idx]
    pct = 100.0 * r["registered_in"] / total_registered if total_registered else None
    return (
        r["minute_utc"], _brasilia(r["minute_utc"]), r["minutes_after_close"],
        r["sections_in"], pct,
    )


def build_calls(out: Path) -> None:
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    conn.execute("DELETE FROM call")
    final = defaultdict(list)
    for r in conn.execute("SELECT round, candidate, votes, share FROM final ORDER BY round, rank"):
        final[r["round"]].append((r["candidate"], r["votes"], r["share"]))

    for rnd, standings in final.items():
        winner = standings[0][0]
        top_two = frozenset(c for c, _, _ in standings[:2])
        has_majority = standings[0][2] > 0.5
        for clock in CLOCK_COLUMNS:
            if (rnd, clock) in UNUSABLE_CLOCKS:
                conn.execute(
                    "INSERT INTO call (round, clock, question, note) VALUES (?, ?, ?, ?)",
                    (rnd, clock, "all", UNUSABLE_CLOCKS[(rnd, clock)]),
                )
                continue
            rows = conn.execute(
                "SELECT * FROM cumulative WHERE round = ? AND clock = ? ORDER BY minute_utc",
                (rnd, clock),
            ).fetchall()
            if not rows:
                continue
            total_registered = rows[-1]["registered_in"] + rows[-1]["registered_out"]
            undated = conn.execute(
                f"SELECT COUNT(*) FROM section WHERE round = ? AND {CLOCK_COLUMNS[clock]} IS NULL",
                (rnd,),
            ).fetchone()[0]

            questions: list[tuple[str, str, list[bool], list[bool], str | None]] = []
            if rnd == 1:
                set_ok = [frozenset((r["leader"], r["second"])) == top_two for r in rows]
                questions.append((
                    "top_two", ",".join(sorted(top_two)), set_ok,
                    [ok and bool(r["top_two_locked"]) for ok, r in zip(set_ok, rows)],
                    "Who reaches the runoff. Lock: third place cannot pass second "
                    "even with every voter still out.",
                ))
            lead_ok = [r["leader"] == winner for r in rows]
            if rnd == 2:
                questions.append((
                    "winner", winner, lead_ok,
                    [ok and bool(r["lead_locked"]) for ok, r in zip(lead_ok, rows)],
                    "Lock: second place cannot pass the leader even with every "
                    "voter still out.",
                ))
            if rnd == 1:
                if has_majority:
                    maj_ok = [ok and (r["leader_share"] or 0) > 0.5 for ok, r in zip(lead_ok, rows)]
                    maj_lock = [ok and bool(r["majority_locked"]) for ok, r in zip(lead_ok, rows)]
                    note = ("Outright win. Lock: leader stays above half even if every "
                            "voter still out votes for someone else.")
                else:
                    maj_ok = maj_lock = [False] * len(rows)
                    note = (f"No outright win: the leader finished with "
                            f"{standings[0][2]:.2%} of valid votes.")
                questions.append((
                    "majority", winner if has_majority else None, maj_ok, maj_lock, note,
                ))

            for question, answer, sticks, locks, note in questions:
                conn.execute(
                    "INSERT INTO call VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        rnd, clock, question, answer,
                        *_point(rows, first_stable(sticks), total_registered),
                        *_point(rows, first_stable(locks), total_registered),
                        undated, note,
                    ),
                )
    conn.commit()
    conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--stage", choices=("all", "sections", "replay", "calls"), default="all"
    )
    args = parser.parse_args(argv)

    if args.stage in ("all", "sections"):
        build_sections(args.root, args.out)
    if args.stage in ("all", "replay"):
        build_replay(args.out)
    if args.stage in ("all", "replay", "calls"):
        build_calls(args.out)
    log(f"Done: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

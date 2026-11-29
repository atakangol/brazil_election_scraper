"""Write a self-contained timelapse page from the night database.

The archives are not opened. This reads ``analysis/night.sqlite`` when that
file already has the cumulative table, and otherwise the completed copy
``analysis/night.v1-20261129.sqlite``.

    python -m analysis.export_timelapse

Opens ``analysis/timelapse.html``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from analysis.build_night import CLOCK_COLUMNS, POLLS_CLOSE

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "timelapse_template.html"
DEFAULT_OUT = HERE / "timelapse.html"
V1 = HERE / "night.v1-20261129.sqlite"

# Clocks that are a real night-of sequence. Round-1 publication times are a
# later republication, and round-1 downloads were taken on 24-25 October.
SERIES: tuple[tuple[int, str], ...] = (
    (1, "receipt"),
    (2, "receipt"),
    (2, "avail"),
    (2, "download"),
)

KEEP = {1: frozenset({"13", "22"}), 2: frozenset({"13", "22"})}

UF_NAMES = {
    "AC": "Acre",
    "AL": "Alagoas",
    "AM": "Amazonas",
    "AP": "Amapá",
    "BA": "Bahia",
    "CE": "Ceará",
    "DF": "Distrito Federal",
    "ES": "Espírito Santo",
    "GO": "Goiás",
    "MA": "Maranhão",
    "MG": "Minas Gerais",
    "MS": "Mato Grosso do Sul",
    "MT": "Mato Grosso",
    "PA": "Pará",
    "PB": "Paraíba",
    "PE": "Pernambuco",
    "PI": "Piauí",
    "PR": "Paraná",
    "RJ": "Rio de Janeiro",
    "RN": "Rio Grande do Norte",
    "RO": "Rondônia",
    "RR": "Roraima",
    "RS": "Rio Grande do Sul",
    "SC": "Santa Catarina",
    "SE": "Sergipe",
    "SP": "São Paulo",
    "TO": "Tocantins",
    "ZZ": "Abroad",
}


def log(*args: object) -> None:
    print(*args, flush=True)


def choose_db(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    night = HERE / "night.sqlite"
    for path in (night, V1):
        if not path.exists():
            continue
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error:
            continue
        try:
            conn.execute("SELECT 1 FROM cumulative LIMIT 1").fetchone()
        except sqlite3.Error:
            conn.close()
            continue
        conn.close()
        return path
    raise SystemExit("No completed night database. Expected analysis/night.sqlite or the v1 copy.")


def open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def minutes_after(rnd: int, minute: str) -> int:
    moment = datetime.strptime(minute, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
    return int((moment - POLLS_CLOSE[rnd]).total_seconds() // 60)


def first_stable(flags: list[bool]) -> int | None:
    start = None
    for i, ok in enumerate(flags):
        if ok:
            if start is None:
                start = i
        else:
            start = None
    return start


def ranked_codes(votes: dict[str, int]) -> list[str]:
    return sorted(votes, key=lambda c: (-votes[c], c))


def largest_remainder(counts: list[int], total: int) -> list[int]:
    """Integer basis points that sum to 10,000."""
    if total <= 0:
        return [0] * len(counts)
    raw = [c * 10000 / total for c in counts]
    floors = [int(x) for x in raw]
    left = 10000 - sum(floors)
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - floors[i]), i))
    for i in order[:left]:
        floors[i] += 1
    return floors


def bp_ratio(part: int, whole: int) -> int:
    if whole <= 0:
        return 0
    return max(0, min(10000, int(part * 10000 / whole + 0.5)))


class Frame:
    def __init__(self, minute: int, votes: dict[str, int], reg_in: int):
        self.minute = minute
        self.votes = votes
        self.reg_in = reg_in


def marks_for_place(frames: list[Frame], total_reg: int) -> list[list]:
    if not frames:
        return []
    final_votes = frames[-1].votes
    if not final_votes or sum(final_votes.values()) <= 0:
        return []
    final_leader = ranked_codes(final_votes)[0]
    lead_ok: list[bool] = []
    lock_ok: list[bool] = []
    for f in frames:
        if sum(f.votes.values()) <= 0:
            lead_ok.append(False)
            lock_ok.append(False)
            continue
        order = ranked_codes(f.votes)
        leader = order[0]
        second = f.votes[order[1]] if len(order) > 1 else 0
        ahead = leader == final_leader
        out = max(total_reg - f.reg_in, 0)
        lead_ok.append(ahead)
        lock_ok.append(ahead and f.votes[leader] - second > out)
    marks = []
    stick = first_stable(lead_ok)
    lock = first_stable(lock_ok)
    if stick is not None:
        marks.append(["Lead sticks", frames[stick].minute])
    if lock is not None:
        marks.append(["Locked", frames[lock].minute])
    return marks


def national_marks(conn: sqlite3.Connection, rnd: int, clock: str) -> list[list]:
    question = "top_two" if rnd == 1 else "winner"
    row = conn.execute(
        """
        SELECT lead_sticks_after_close_min, lock_after_close_min
        FROM call WHERE round = ? AND clock = ? AND question = ?
        """,
        (rnd, clock, question),
    ).fetchone()
    if row is None:
        return []
    stick_label = "Runoff pair set" if rnd == 1 else "Lead sticks"
    lock_label = "Third locked out" if rnd == 1 else "Locked"
    marks = []
    if row["lead_sticks_after_close_min"] is not None:
        marks.append([stick_label, row["lead_sticks_after_close_min"]])
    if row["lock_after_close_min"] is not None:
        marks.append([lock_label, row["lock_after_close_min"]])
    return marks


def to_rows(frames: list[Frame], order: list[str], total_reg: int) -> list[list[int]]:
    rows = []
    last_shares: list[int] | None = None
    for f in frames:
        valid = sum(f.votes.values())
        if valid <= 0:
            if last_shares is None:
                continue
            shares = last_shares
        else:
            shares = largest_remainder([f.votes.get(c, 0) for c in order], valid)
            last_shares = shares
        rows.append([f.minute, *shares, bp_ratio(f.reg_in, total_reg)])
    return rows


def trim(rows: list[list[int]], marks: list[list]) -> list[list[int]]:
    """Keep the night through 99% counted, the call marks, and the final minute."""
    if not rows:
        return rows
    limit_at = len(rows) - 1
    for i, row in enumerate(rows):
        if row[-1] >= 9900:
            limit_at = i
            break
    limit = rows[limit_at][0]
    for mark in marks:
        limit = max(limit, mark[1])
    kept = [row for row in rows if row[0] <= limit]
    if rows[-1][0] > kept[-1][0]:
        kept.append(rows[-1])
    return kept


def cand_order(final_votes: dict[str, int], rnd: int) -> list[str]:
    """Final leader first. The two main ballot numbers always get a row."""
    votes = {c: final_votes.get(c, 0) for c in KEEP[rnd]}
    other = final_votes.get("other", 0)
    if other > 0:
        votes["other"] = other
    return ranked_codes(votes)


def load_national(conn: sqlite3.Connection, rnd: int, clock: str) -> tuple[list[Frame], int, int]:
    grouped: dict[int, Frame] = {}
    total_reg = 0
    for row in conn.execute(
        """
        SELECT c.minutes_after_close, c.registered_in, c.registered_out,
               c.valid, v.candidate, v.votes
        FROM cumulative AS c
        JOIN cumulative_vote AS v
          ON v.round = c.round AND v.clock = c.clock AND v.minute_utc = c.minute_utc
        WHERE c.round = ? AND c.clock = ? AND c.minutes_after_close >= 0
        ORDER BY c.minute_utc
        """,
        (rnd, clock),
    ):
        minute = row["minutes_after_close"]
        frame = grouped.get(minute)
        if frame is None:
            frame = Frame(minute, {}, row["registered_in"])
            grouped[minute] = frame
            total_reg = row["registered_in"] + row["registered_out"]
        key = row["candidate"] if row["candidate"] in KEEP[rnd] else "other"
        frame.votes[key] = frame.votes.get(key, 0) + row["votes"]
    frames = [grouped[m] for m in sorted(grouped)]
    early = conn.execute(
        """
        SELECT sections_in FROM cumulative
        WHERE round = ? AND clock = ? AND minutes_after_close < 0
        ORDER BY minute_utc DESC LIMIT 1
        """,
        (rnd, clock),
    ).fetchone()
    return frames, total_reg, (early["sections_in"] if early else 0)


def load_state_maps(
    conn: sqlite3.Connection, rnd: int, clock: str
) -> tuple[dict, dict, dict]:
    col = CLOCK_COLUMNS[clock]
    registered: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    sections: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for uf, minute, reg, n in conn.execute(
        f"""
        SELECT uf, substr({col}, 1, 16), SUM(COALESCE(registered, 0)), COUNT(*)
        FROM section
        WHERE round = ? AND {col} IS NOT NULL
        GROUP BY 1, 2
        """,
        (rnd,),
    ):
        registered[uf][minute] = reg
        sections[uf][minute] = n
    votes: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    log(f"  aggregating round {rnd} {clock} votes")
    for uf, minute, cand, n in conn.execute(
        f"""
        SELECT s.uf, substr(s.{col}, 1, 16), v.candidate, SUM(v.votes)
        FROM section AS s
        JOIN section_vote AS v
          ON v.round = s.round AND v.uf = s.uf
         AND v.municipality_code = s.municipality_code
         AND v.zone = s.zone AND v.section = s.section
         AND v.bu_hash = s.bu_hash
        WHERE s.round = ? AND s.{col} IS NOT NULL
        GROUP BY 1, 2, 3
        """,
        (rnd,),
    ):
        key = cand if cand in KEEP[rnd] else "other"
        votes[uf][minute][key] += n
    return registered, sections, votes


def walk_state(
    rnd: int,
    registered: dict[str, int],
    section_counts: dict[str, int],
    vote_minutes: dict[str, dict[str, int]],
    total_reg: int,
) -> tuple[list[Frame], int]:
    minutes = sorted(set(registered) | set(vote_minutes) | set(section_counts))
    running: dict[str, int] = defaultdict(int)
    reg_in = 0
    frames: list[Frame] = []
    early = 0
    opening: Frame | None = None
    for minute in minutes:
        reg_in += registered.get(minute, 0)
        for cand, n in vote_minutes.get(minute, {}).items():
            running[cand] += n
        after = minutes_after(rnd, minute)
        if after < 0:
            opening = Frame(0, dict(running), reg_in)
            early += section_counts.get(minute, 0)
            continue
        if after > 0 and not frames and opening is not None:
            frames.append(opening)
        frames.append(Frame(after, dict(running), reg_in))
    if not frames and opening is not None:
        frames.append(opening)
    return frames, early


def series_record(
    frames: list[Frame], marks: list[list], total_reg: int, early: int, rnd: int
) -> dict:
    if not frames:
        return {"c": [], "early": early, "marks": [], "f": []}
    order = cand_order(frames[-1].votes, rnd)
    rows = trim(to_rows(frames, order, total_reg), marks)
    return {"c": order, "early": early, "marks": marks, "f": rows}


def build(conn: sqlite3.Connection) -> dict:
    revisions = conn.execute("SELECT MAX(revision) FROM section").fetchone()[0]
    if revisions:
        raise SystemExit(
            f"section revisions are present ({revisions}). "
            "This exporter sums one ballot per section and will not guess."
        )

    weight = dict(
        conn.execute(
            """
            SELECT uf, SUM(COALESCE(valid, 0))
            FROM section WHERE round = 2 GROUP BY uf
            """
        )
    )
    totals = {
        rnd: dict(
            conn.execute(
                """
                SELECT uf, SUM(COALESCE(registered, 0))
                FROM section WHERE round = ? GROUP BY uf
                """,
                (rnd,),
            )
        )
        for rnd in (1, 2)
    }
    places = [["BR", "Brazil", "National"]]
    for uf, _votes in sorted(weight.items(), key=lambda kv: (-kv[1], kv[0])):
        places.append([uf, UF_NAMES.get(uf, uf), "State"])

    series: dict[str, dict] = {}
    # Cache state maps per (round, clock); national is read from cumulative.
    for rnd, clock in SERIES:
        log(f"Round {rnd} {clock}")
        nat_frames, nat_reg, nat_early = load_national(conn, rnd, clock)
        nat_marks = national_marks(conn, rnd, clock)
        series[f"{rnd}|{clock}|BR"] = series_record(
            nat_frames, nat_marks, nat_reg, nat_early, rnd
        )
        nat_final = nat_frames[-1].votes if nat_frames else {}

        registered, sections, votes = load_state_maps(conn, rnd, clock)
        summed: dict[str, int] = defaultdict(int)
        for uf in weight:
            frames, early = walk_state(
                rnd,
                registered.get(uf, {}),
                sections.get(uf, {}),
                votes.get(uf, {}),
                totals[rnd].get(uf, 0),
            )
            marks = marks_for_place(frames, totals[rnd].get(uf, 0))
            series[f"{rnd}|{clock}|{uf}"] = series_record(
                frames, marks, totals[rnd].get(uf, 0), early, rnd
            )
            if frames:
                for cand, n in frames[-1].votes.items():
                    summed[cand] += n
        for cand, n in nat_final.items():
            if summed[cand] != n:
                raise SystemExit(
                    f"Round {rnd} {clock}: states sum to {summed[cand]:,} for {cand}, "
                    f"national cumulative has {n:,}."
                )
        rec = series[f"{rnd}|{clock}|BR"]
        last = rec["f"][-1]
        log(
            f"  Brazil {len(rec['f'])} steps, early sections {nat_early:,}, "
            f"marks {rec['marks']}, counted {last[-1] / 100:.2f}%"
        )

    final_check(conn, series)
    return {
        "source": conn.execute("SELECT file FROM pragma_database_list WHERE seq = 0").fetchone()["file"],
        "places": places,
        "clocks": {"1": ["receipt"], "2": ["receipt", "avail", "download"]},
        "clockLabel": {
            "receipt": "TSE receipt",
            "avail": "Published",
            "download": "Downloaded",
        },
        "series": series,
    }


def final_check(conn: sqlite3.Connection, series: dict) -> None:
    """Last national step matches the final table, within a basis point."""
    for rnd, clock in ((1, "receipt"), (2, "receipt")):
        rec = series[f"{rnd}|{clock}|BR"]
        last = rec["f"][-1]
        official = {
            row["candidate"]: row["share"]
            for row in conn.execute(
                "SELECT candidate, share FROM final WHERE round = ?", (rnd,)
            )
        }
        folded = {}
        for cand, share in official.items():
            key = cand if cand in KEEP[rnd] else "other"
            folded[key] = folded.get(key, 0) + share
        for i, cand in enumerate(rec["c"]):
            got = last[1 + i] / 10000
            gap = abs(got - folded.get(cand, 0))
            if gap > 0.0002:
                raise SystemExit(
                    f"Round {rnd} final {cand} is {folded.get(cand, 0):.4%}, "
                    f"last frame has {got:.4%}."
                )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    db = choose_db(args.db)
    log(f"Reading {db}")
    conn = open_ro(db)
    try:
        payload = build(conn)
    finally:
        conn.close()
    # The connection path is absolute; keep the file name only.
    payload["source"] = db.name
    html = TEMPLATE.read_text(encoding="utf-8")
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    if "__TIMELAPSE_DATA__" not in html:
        raise SystemExit("Template is missing __TIMELAPSE_DATA__.")
    args.out.write_text(html.replace("__TIMELAPSE_DATA__", blob), encoding="utf-8")
    log(f"Wrote {args.out} ({args.out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

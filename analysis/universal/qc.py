"""Universal ballot-box quality control on a canonical election.

Hard checks (FAIL):  sum(votes) == valid_votes, valid_votes + invalid_votes == ballots_in_box
Soft checks (WARN):  ballots_in_box <= turnout <= registered, turnout ratio bounds,
                     stations without votes, missing values, arrival-time coverage
"""

from __future__ import annotations

from collections import Counter
from statistics import median

from analysis.universal.schema import INT_COLUMNS, STATION_COLUMNS, Election, format_ts


def _ex(items: list, n: int = 5) -> list:
    return items[:n]


def run_qc(e: Election, *, turnout_bounds: tuple[float, float] = (0.05, 0.98), examples: int = 5) -> dict:
    checks: dict[str, dict] = {}

    def add(name: str, level: str, bad: list, total: int, note: str = "") -> None:
        checks[name] = {"level": level if bad else "ok", "n_bad": len(bad), "n_checked": total,
                        "examples": _ex(bad, examples), "note": note}

    vote_sum, ballot_sum, over_reg, over_turn, ratio_bad, zero_reg, no_votes = [], [], [], [], [], [], []
    n_vs = n_bs = n_or = n_ot = n_ratio = 0
    for s in e.stations:
        sid = s["station_id"]
        row = e.votes.get(sid, {})
        tv = sum(row.values())
        if not row:
            no_votes.append(sid)
        if s["valid_votes"] is not None:
            n_vs += 1
            if tv != s["valid_votes"]:
                vote_sum.append(f"{sid}: sum={tv} valid={s['valid_votes']}")
        if None not in (s["valid_votes"], s["invalid_votes"], s["ballots_in_box"]):
            n_bs += 1
            if s["valid_votes"] + s["invalid_votes"] != s["ballots_in_box"]:
                ballot_sum.append(f"{sid}: {s['valid_votes']}+{s['invalid_votes']}!={s['ballots_in_box']}")
        if None not in (s["turnout"], s["registered"]):
            n_or += 1
            if s["turnout"] > s["registered"]:
                over_reg.append(f"{sid}: turnout={s['turnout']} registered={s['registered']}")
            if s["registered"] == 0:
                zero_reg.append(sid)
            else:
                n_ratio += 1
                r = s["turnout"] / s["registered"]
                if not (turnout_bounds[0] <= r <= turnout_bounds[1]):
                    ratio_bad.append(f"{sid}: {r:.1%}")
        if None not in (s["ballots_in_box"], s["turnout"]):
            n_ot += 1
            if s["ballots_in_box"] > s["turnout"]:
                over_turn.append(f"{sid}: ballots={s['ballots_in_box']} turnout={s['turnout']}")
    n = len(e.stations)
    add("vote_sum_equals_valid", "FAIL", vote_sum, n_vs)
    add("valid_plus_invalid_equals_ballots", "FAIL", ballot_sum, n_bs)
    add("turnout_le_registered", "WARN", over_reg, n_or)
    add("ballots_le_turnout", "WARN", over_turn, n_ot)
    add("turnout_ratio_in_bounds", "WARN", ratio_bad, n_ratio,
        f"bounds {turnout_bounds[0]:.0%}-{turnout_bounds[1]:.0%}")
    add("registered_nonzero", "WARN", zero_reg, n_or)
    add("station_has_votes", "WARN", no_votes, n)

    missing = {c: sum(1 for s in e.stations if s[c] in (None, "")) for c in STATION_COLUMNS if c != "station_id"}
    arrivals = sorted(s["arrival_ts_utc"] for s in e.stations if s["arrival_ts_utc"] is not None)
    arrival = {"n_with_arrival": len(arrivals), "coverage": (len(arrivals) / n if n else 0.0),
               "distinct_timestamps": len(set(arrivals))}
    if arrivals:
        arrival.update(first=format_ts(arrivals[0]), last=format_ts(arrivals[-1]),
                       span_hours=round((arrivals[-1] - arrivals[0]).total_seconds() / 3600, 2))
        for q in (0.5, 0.9, 0.99):
            arrival[f"p{int(q * 100)}"] = format_ts(arrivals[min(len(arrivals) - 1, int(q * len(arrivals)))])
        top_ts, top_n = Counter(arrivals).most_common(1)[0]
        arrival["largest_tie"] = {"ts": format_ts(top_ts), "stations": top_n}
    if n and len(arrivals) < n:
        checks["arrival_coverage"] = {"level": "WARN", "n_bad": n - len(arrivals), "n_checked": n,
                                      "examples": [], "note": "stations without arrival_ts_utc"}

    totals = e.totals()
    tv = sum(totals.values())
    contestants = sorted(
        ({"id": cid, "name": e.contestant_name(cid), "votes": v, "share": (v / tv if tv else 0.0)}
         for cid, v in totals.items()), key=lambda r: -r["votes"])
    regs = [s["registered"] for s in e.stations if s["registered"] is not None]
    sums = {c: sum(s[c] for s in e.stations if s[c] is not None) for c in INT_COLUMNS}
    levels = [c["level"] for c in checks.values()]
    status = "FAIL" if "FAIL" in levels else ("WARN" if "WARN" in levels else "PASS")
    return {
        "election": e.label, "status": status, "stations": n,
        "admin1_units": len({s["admin1_code"] for s in e.stations}),
        "admin2_units": len({s["admin2_code"] for s in e.stations}),
        "totals": sums, "turnout_rate": (sums["turnout"] / sums["registered"] if sums["registered"] else None),
        "registered_per_station": {"median": median(regs) if regs else None, "max": max(regs) if regs else None},
        "checks": checks, "missing": missing, "arrival": arrival, "contestants": contestants,
    }


def format_qc(rep: dict, top: int = 6) -> str:
    out = [f"QC {rep['election']}: {rep['status']}  stations={rep['stations']:,} "
           f"admin1={rep['admin1_units']} admin2={rep['admin2_units']}"]
    t = rep["totals"]
    tr = rep["turnout_rate"]
    out.append(f"  registered={t['registered']:,} turnout={t['turnout']:,}"
               + (f" ({tr:.2%})" if tr is not None else "")
               + f" valid={t['valid_votes']:,} invalid={t['invalid_votes']:,}")
    for name, c in rep["checks"].items():
        mark = {"ok": "ok  ", "WARN": "WARN", "FAIL": "FAIL"}[c["level"]]
        line = f"  [{mark}] {name}: {c['n_bad']:,} bad / {c['n_checked']:,}"
        if c.get("note"):
            line += f"  ({c['note']})"
        if c["n_bad"] and c["examples"]:
            line += f"  e.g. {'; '.join(map(str, c['examples'][:3]))}"
        out.append(line)
    miss = {k: v for k, v in rep["missing"].items() if v}
    out.append("  missing: " + (", ".join(f"{k}={v:,}" for k, v in miss.items()) if miss else "none"))
    a = rep["arrival"]
    if a["n_with_arrival"]:
        out.append(f"  arrival: {a['coverage']:.2%} covered, {a['distinct_timestamps']:,} distinct ts, "
                   f"{a['first']} -> {a['last']} (p50 {a['p50']}, p90 {a['p90']}), "
                   f"largest tie {a['largest_tie']['stations']} @ {a['largest_tie']['ts']}")
    else:
        out.append("  arrival: none")
    out.append("  top: " + ", ".join(f"{c['name']} {c['share']:.2%}" for c in rep["contestants"][:top]))
    return "\n".join(out)

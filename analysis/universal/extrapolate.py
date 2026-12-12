"""Universal arrival-order live extrapolation and backtesting.

Replays a finished election in the order its ballot boxes arrived (stations.csv
arrival_ts_utc; ties broken by a seeded hash of station_id so file order does not
leak in; stations with no arrival time come last). At each checkpoint (share of
stations counted) it projects the final contestant shares with:

  naive           cumulative raw share of the counted boxes
  strat_admin1    per-stratum vote rate (votes / registered) of counted boxes, applied
  strat_admin2    to the registered voters of every uncounted box in that stratum;
  cluster         strata with nothing counted fall back to the next level
  cluster_admin1  (cluster -> admin2 -> admin1 -> national)

Registered voters per box are known before election night in every system this was
designed for, so the projection uses only information available at that moment.
Cluster strata must come from pre-election information (features.csv or a prior
election), never from the election being replayed.

Error = |projected share - final share| in percentage points, averaged over all
contestants (MAE) and the worst contestant (max), plus whether the leader is right.
"""

from __future__ import annotations

import math
import zlib
from datetime import datetime

from analysis.universal.schema import Election, format_ts

CHECKPOINTS = (0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90)

Strata = dict  # station_id -> hashable key or None


def arrival_order(e: Election, *, seed: int = 0) -> tuple[list[str], int]:
    """Station ids in arrival order and the number of stations without an arrival time."""
    keyed = []
    missing = 0
    for i, s in enumerate(e.stations):
        ts: datetime | None = s["arrival_ts_utc"]
        tie = zlib.crc32(f"{seed}:{s['station_id']}".encode("utf-8"))
        if ts is None:
            missing += 1
            keyed.append(((1, 0.0, i, tie), s["station_id"]))
        else:
            keyed.append(((0, ts.timestamp(), tie, i), s["station_id"]))
    keyed.sort(key=lambda kv: kv[0])
    return [sid for _, sid in keyed], missing


def project_shares(e: Election, counted: set[str], levels: list[Strata] | None) -> dict[str, float]:
    """Projected final shares given the counted station set.

    levels=None -> naive (counted votes only). Otherwise levels[0] is the stratum
    map and levels[1:] are fallbacks tried in order; the national counted rate is
    the last resort.
    """
    cids = e.contestant_ids
    proj = {c: 0.0 for c in cids}
    for sid in counted:
        for c, v in e.votes.get(sid, {}).items():
            proj[c] = proj.get(c, 0.0) + v
    if levels:
        reg_of = {s["station_id"]: (s["registered"] or 0) for s in e.stations}
        nat_reg = sum(reg_of[sid] for sid in counted)
        nat_rate = {c: (proj[c] / nat_reg if nat_reg else 0.0) for c in proj}
        aggs: list[dict] = []
        for lvl in levels:
            agg: dict = {}
            for sid in counted:
                key = lvl.get(sid)
                if key is None:
                    continue
                a = agg.setdefault(key, [0, {}])
                a[0] += reg_of[sid]
                for c, v in e.votes.get(sid, {}).items():
                    a[1][c] = a[1].get(c, 0) + v
            aggs.append(agg)
        pending: dict = {}  # (level, key) -> uncounted registered
        for s in e.stations:
            sid = s["station_id"]
            if sid in counted:
                continue
            target = None
            for li, lvl in enumerate(levels):
                key = lvl.get(sid)
                if key is not None and key in aggs[li] and aggs[li][key][0] > 0:
                    target = (li, key)
                    break
            pending[target] = pending.get(target, 0) + reg_of[sid]
        for target, reg in pending.items():
            if target is None:
                for c in proj:
                    proj[c] += reg * nat_rate[c]
            else:
                a_reg, a_votes = aggs[target[0]][target[1]]
                for c, v in a_votes.items():
                    proj[c] = proj.get(c, 0.0) + reg * v / a_reg
    tot = sum(proj.values())
    return {c: (v / tot if tot else 0.0) for c, v in proj.items()}


def default_methods(e: Election, clusters: dict[str, int | None] | None = None) -> dict[str, list[Strata] | None]:
    a1 = {s["station_id"]: (s["admin1_code"] or None) for s in e.stations}
    a2 = {s["station_id"]: ((s["admin1_code"], s["admin2_code"]) if s["admin2_code"] else None) for s in e.stations}
    methods: dict[str, list[Strata] | None] = {
        "naive": None,
        "strat_admin1": [a1],
        "strat_admin2": [a2, a1],
    }
    if clusters and any(v is not None for v in clusters.values()):
        cl = {sid: clusters.get(sid) for sid in a1}
        cl_a1 = {sid: ((cl[sid], a1[sid]) if cl[sid] is not None and a1[sid] else None) for sid in a1}
        methods["cluster"] = [cl, a2, a1]
        methods["cluster_admin1"] = [cl_a1, cl, a1]
    return methods


def backtest(e: Election, *, clusters: dict[str, int | None] | None = None,
             checkpoints: tuple[float, ...] = CHECKPOINTS, seed: int = 0,
             methods: dict[str, list[Strata] | None] | None = None) -> dict:
    order, n_missing = arrival_order(e, seed=seed)
    final = e.shares()
    leader = max(final, key=final.get) if final else None
    methods = methods or default_methods(e, clusters)
    by_id = e.by_id()
    total_reg = sum((s["registered"] or 0) for s in e.stations) or 1
    rows = []
    for p in checkpoints:
        n = max(1, min(len(order), math.ceil(p * len(order))))
        counted = set(order[:n])
        last = by_id[order[n - 1]]["arrival_ts_utc"]
        row = {"checkpoint": p, "stations_counted": n,
               "registered_counted": sum((by_id[s]["registered"] or 0) for s in counted) / total_reg,
               "cutoff_ts_utc": format_ts(last) if last else "", "methods": {}}
        for name, levels in methods.items():
            proj = project_shares(e, counted, levels)
            errs = {c: abs(proj.get(c, 0.0) - final[c]) * 100 for c in final}
            worst = max(errs, key=errs.get) if errs else None
            row["methods"][name] = {
                "mae_pp": sum(errs.values()) / len(errs) if errs else 0.0,
                "max_pp": errs[worst] if worst else 0.0,
                "worst": worst,
                "leader_ok": (max(proj, key=proj.get) == leader) if proj else False,
                "leader_share": proj.get(leader, 0.0) if leader else 0.0,
            }
        rows.append(row)
    return {"election": e.label, "stations": len(order), "stations_without_arrival": n_missing,
            "arrival_source": e.meta.get("arrival_source"), "final_shares": final, "leader": leader,
            "methods": list(methods), "rows": rows, "seed": seed}


def format_backtest(e: Election, res: dict, top: int = 4) -> str:
    fs = res["final_shares"]
    best = sorted(fs, key=fs.get, reverse=True)[:top]
    out = [f"Backtest {res['election']}: {res['stations']:,} stations, arrival_source={res['arrival_source']}, "
           f"without arrival={res['stations_without_arrival']:,}",
           "  final: " + ", ".join(f"{e.contestant_name(c)} {fs[c]:.2%}" for c in best)]
    names = res["methods"]
    head = f"  {'counted':>7} {'reg%':>6} {'cutoff (UTC)':>20} | " + " | ".join(f"{m:>16}" for m in names)
    out.append(head)
    out.append("  " + "-" * (len(head) - 2))
    for r in res["rows"]:
        cells = []
        for m in names:
            x = r["methods"][m]
            cells.append(f"{x['mae_pp']:5.2f}/{x['max_pp']:5.2f}{'' if x['leader_ok'] else '!':1}".rjust(16))
        out.append(f"  {r['checkpoint']:>7.0%} {r['registered_counted']:>6.1%} {r['cutoff_ts_utc'][:19]:>20} | "
                   + " | ".join(cells))
    out.append("  cells = MAE pp / max pp over all contestants; '!' = projected leader wrong")
    return "\n".join(out)

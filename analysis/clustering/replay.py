"""Replay Round 2 in arrival order and extrapolate by cluster.

Naive
    Share of ballot 13 among valid votes already in. This is the official screen.

Level
    A cluster's share is the valid-vote share of its reported sections.
    Unreported sections in that cluster are given that share. Their expected
    valid votes are the section's Round 2 roll times the cluster's observed
    valid/registered turnout. A cluster with no valid votes yet uses the
    national share and the national turnout. With one cluster this is the
    naive share exactly.

Swing
    Unreported sections are given their own Round 1 two-candidate share plus
    the cluster's observed swing, clipped to [0, 1]. Swing is the valid-vote-
    weighted mean of (Round 2 share − Round 1 two-candidate share) on sections
    already in. A cluster with no such section uses the national swing. A
    section with no Round 1 votes for 13 or 22 uses the level imputation.
    Expected valid votes use the same turnout as the level model.

k = 1 is uniform national level, and uniform national swing.

A call for ballot 13 sticks at the first checkpoint from which every later
checkpoint has its predicted share strictly above one half. That is the same
suffix rule as ``analysis.build_night.first_stable``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from analysis.clustering.frame import SectionFrame

# Polls close 17:00 Brasília = 20:00 UTC on 25 October 2026.
POLLS_CLOSE = np.datetime64("2026-10-25T20:00")


def first_stable(flags: list[bool]) -> int | None:
    """Index from which every later flag is true. Matches the night replay."""
    start = None
    for i, ok in enumerate(flags):
        if ok:
            if start is None:
                start = i
        else:
            start = None
    return start


def receipt_order(receipt: np.ndarray) -> np.ndarray:
    """Section indices in receipt order. Missing timestamps sort last."""
    missing = np.isnat(receipt)
    key = np.empty(receipt.shape[0], dtype=np.int64)
    key[missing] = np.iinfo(np.int64).max
    if np.any(~missing):
        key[~missing] = receipt[~missing].astype(np.int64)
    return np.argsort(key, kind="mergesort")


def minute_ends(receipt: np.ndarray, order: np.ndarray) -> np.ndarray:
    """Exclusive ends in ``order`` after each distinct receipt minute.

    Sections with no timestamp form one final batch.
    """
    n = order.shape[0]
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    missing = np.isnat(receipt[order])
    n_dated = int((~missing).sum())
    # Missing stamps were sorted last, so they are a suffix.
    if n_dated and missing[:n_dated].any():
        raise RuntimeError("receipt order did not place missing timestamps last")
    parts: list[np.ndarray] = []
    if n_dated:
        mv = receipt[order[:n_dated]].astype("datetime64[m]").astype(np.int64)
        cuts = np.flatnonzero(mv[1:] != mv[:-1]) + 1
        parts.append(np.concatenate([cuts, np.array([n_dated], dtype=np.int64)]))
    if n_dated < n:
        parts.append(np.array([n], dtype=np.int64))
    return np.concatenate(parts) if parts else np.array([n], dtype=np.int64)


def fraction_ends(registered: np.ndarray, order: np.ndarray, step_pct: float) -> np.ndarray:
    """Exclusive ends where the cumulative registered share crosses each step."""
    n = order.shape[0]
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    reg = np.cumsum(registered[order].astype(np.float64))
    total = float(registered.sum())
    if total <= 0 or step_pct <= 0:
        return np.array([n], dtype=np.int64)
    pct = reg / total * 100.0
    thresholds = np.arange(step_pct, 100.0, step_pct)
    idx = np.searchsorted(pct, thresholds, side="left")
    ends = np.unique(np.concatenate([idx + 1, [n]])).astype(np.int64)
    return ends[ends >= 1]


def clock_fields(stamp: np.datetime64) -> tuple[str, str, float]:
    """UTC minute, Brasília minute, minutes after the 17:00 close."""
    if np.isnat(stamp):
        return "", "", float("nan")
    minute = stamp.astype("datetime64[m]")
    utc = str(minute) + "Z"
    brt = str(minute - np.timedelta64(3, "h")).replace("T", " ")
    delta = float((minute - POLLS_CLOSE) / np.timedelta64(1, "m"))
    return utc, brt, delta


def share_from_totals(
    variant: str,
    *,
    labels: np.ndarray,
    reported: np.ndarray,
    r2_registered: np.ndarray,
    r1_tc: np.ndarray,
    v13: np.ndarray,
    valid: np.ndarray,
    reg: np.ndarray,
    sw_v13: np.ndarray,
    sw_valid: np.ndarray,
    sw_r1: np.ndarray,
    reg_all: np.ndarray,
) -> float:
    """National share of ballot 13 from cluster sums and the unreported rows.

    ``v13``, ``valid`` and ``reg`` are sums over reported sections.
    ``sw_*`` are the same sums restricted to reported sections with a Round 1
    two-candidate share. ``reg_all`` is the Round 2 roll of every section.
    """
    if variant not in ("level", "swing"):
        raise ValueError(f"unknown variant {variant!r}")
    nat_v13 = float(v13.sum())
    nat_valid = float(valid.sum())
    nat_reg = float(reg.sum())
    if nat_valid <= 0:
        return float("nan")
    nat_share = nat_v13 / nat_valid
    nat_turn = nat_valid / nat_reg if nat_reg > 0 else 0.0
    has = valid > 0
    share_c = np.full(v13.shape[0], nat_share, dtype=np.float64)
    turn_c = np.full(v13.shape[0], nat_turn, dtype=np.float64)
    share_c[has] = v13[has] / valid[has]
    ok_turn = has & (reg > 0)
    turn_c[ok_turn] = valid[ok_turn] / reg[ok_turn]

    if variant == "level":
        unreg = np.maximum(reg_all - reg, 0.0)
        imp_v = unreg * turn_c
        den = nat_valid + float(imp_v.sum())
        if den <= 0:
            return float("nan")
        return (nat_v13 + float((imp_v * share_c).sum())) / den

    nat_sw = float(sw_valid.sum())
    if nat_sw > 0:
        nat_swing = (float(sw_v13.sum()) - float(sw_r1.sum())) / nat_sw
    else:
        nat_swing = 0.0
    has_sw = sw_valid > 0
    swing_c = np.full(v13.shape[0], nat_swing, dtype=np.float64)
    swing_c[has_sw] = (sw_v13[has_sw] - sw_r1[has_sw]) / sw_valid[has_sw]

    un = ~reported
    if not np.any(un):
        return nat_share
    lab_u = labels[un]
    base = r1_tc[un]
    pred = np.clip(base + swing_c[lab_u], 0.0, 1.0)
    miss = ~np.isfinite(base)
    if np.any(miss):
        pred = np.array(pred, copy=True)
        pred[miss] = share_c[lab_u[miss]]
    ev = r2_registered[un].astype(np.float64) * turn_c[lab_u]
    den = nat_valid + float(ev.sum())
    if den <= 0:
        return float("nan")
    return (nat_v13 + float(np.dot(pred, ev))) / den


def forecast_share(
    variant: str,
    *,
    labels: np.ndarray,
    reported: np.ndarray,
    r2_v13: np.ndarray,
    r2_valid: np.ndarray,
    r2_registered: np.ndarray,
    r1_tc: np.ndarray,
) -> float:
    """Reference forecast from a boolean reported-mask. Used by tests."""
    if variant == "naive":
        m = reported
        den = float(r2_valid[m].sum())
        if den <= 0:
            return float("nan")
        return float(r2_v13[m].sum()) / den
    labels = np.asarray(labels)
    k = int(labels.max()) + 1 if labels.size else 0
    if k <= 0:
        return float("nan")

    def bc(mask: np.ndarray, weights: np.ndarray) -> np.ndarray:
        idx = np.flatnonzero(mask)
        if idx.size == 0:
            return np.zeros(k, dtype=np.float64)
        return np.bincount(labels[idx], weights=weights[idx].astype(np.float64), minlength=k).astype(np.float64)

    finite = np.isfinite(r1_tc)
    return share_from_totals(
        variant,
        labels=labels,
        reported=reported,
        r2_registered=r2_registered,
        r1_tc=r1_tc,
        v13=bc(reported, r2_v13),
        valid=bc(reported, r2_valid),
        reg=bc(reported, r2_registered),
        sw_v13=bc(reported & finite, r2_v13),
        sw_valid=bc(reported & finite, r2_valid),
        sw_r1=bc(reported & finite, np.where(finite, r1_tc * r2_valid, 0.0)),
        reg_all=np.bincount(labels, weights=r2_registered.astype(np.float64), minlength=k).astype(np.float64),
    )


@dataclass
class Series:
    order: str
    variant: str
    k: int | None
    minute_utc: np.ndarray
    brasilia: np.ndarray
    minutes_after_close: np.ndarray
    sections_in: np.ndarray
    registered_pct: np.ndarray
    valid_pct: np.ndarray
    share_13: np.ndarray

    def stick(self) -> int | None:
        flags = [bool(np.isfinite(s) and s > 0.5) for s in self.share_13]
        return first_stable(flags)


def _add(acc: np.ndarray, lab: np.ndarray, weights: np.ndarray) -> None:
    if lab.size == 0:
        return
    acc += np.bincount(lab, weights=weights.astype(np.float64), minlength=acc.shape[0])


def _replay_variant(
    frame: SectionFrame,
    labels: np.ndarray,
    order: np.ndarray,
    ends: np.ndarray,
    variant: str,
) -> np.ndarray:
    n = frame.n
    k = int(labels.max()) + 1
    v13 = np.zeros(k, dtype=np.float64)
    valid = np.zeros(k, dtype=np.float64)
    reg = np.zeros(k, dtype=np.float64)
    sw_v13 = np.zeros(k, dtype=np.float64)
    sw_valid = np.zeros(k, dtype=np.float64)
    sw_r1 = np.zeros(k, dtype=np.float64)
    reg_all = np.bincount(
        labels, weights=frame.r2_registered.astype(np.float64), minlength=k
    ).astype(np.float64)
    r2_valid = frame.r2_valid
    finite = np.isfinite(frame.r1_tc)
    reported = np.zeros(n, dtype=bool)
    shares = np.empty(ends.shape[0], dtype=np.float64)
    prev = 0
    for t, end in enumerate(ends):
        idx = order[prev:int(end)]
        lab = labels[idx]
        _add(v13, lab, frame.r2_v13[idx])
        _add(valid, lab, r2_valid[idx])
        _add(reg, lab, frame.r2_registered[idx])
        fin = finite[idx]
        if np.any(fin):
            sel = idx[fin]
            w = r2_valid[sel]
            _add(sw_valid, lab[fin], w)
            _add(sw_v13, lab[fin], frame.r2_v13[sel])
            _add(sw_r1, lab[fin], frame.r1_tc[sel] * w)
        reported[idx] = True
        prev = int(end)
        shares[t] = share_from_totals(
            variant,
            labels=labels,
            reported=reported,
            r2_registered=frame.r2_registered,
            r1_tc=frame.r1_tc,
            v13=v13,
            valid=valid,
            reg=reg,
            sw_v13=sw_v13,
            sw_valid=sw_valid,
            sw_r1=sw_r1,
            reg_all=reg_all,
        )
    return shares


def _checkpoint_table(
    frame: SectionFrame,
    order: np.ndarray,
    ends: np.ndarray,
    *,
    with_clock: bool,
) -> dict[str, np.ndarray]:
    n_end = ends.shape[0]
    minute_utc = np.empty(n_end, dtype=object)
    brasilia = np.empty(n_end, dtype=object)
    after = np.empty(n_end, dtype=np.float64)
    sections = ends.astype(np.int64)
    reg_cum = np.cumsum(frame.r2_registered[order].astype(np.int64))
    val_cum = np.cumsum(frame.r2_valid[order].astype(np.int64))
    reg_total = int(frame.r2_registered.sum()) or 1
    val_total = int(frame.r2_valid.sum()) or 1
    registered_pct = np.empty(n_end, dtype=np.float64)
    valid_pct = np.empty(n_end, dtype=np.float64)
    for t, end in enumerate(ends):
        last = order[int(end) - 1]
        if with_clock:
            minute_utc[t], brasilia[t], after[t] = clock_fields(frame.receipt[last])
        else:
            minute_utc[t], brasilia[t], after[t] = "", "", float("nan")
        registered_pct[t] = 100.0 * float(reg_cum[int(end) - 1]) / reg_total
        valid_pct[t] = 100.0 * float(val_cum[int(end) - 1]) / val_total
    return {
        "minute_utc": minute_utc,
        "brasilia": brasilia,
        "minutes_after_close": after,
        "sections_in": sections,
        "registered_pct": registered_pct,
        "valid_pct": valid_pct,
    }


def replay(
    frame: SectionFrame,
    labels_by_k: dict[int, np.ndarray],
    *,
    order_name: str,
    order: np.ndarray,
    ends: np.ndarray,
    with_clock: bool,
) -> list[Series]:
    """Naive series plus level and swing for each k, on one arrival order."""
    table = _checkpoint_table(frame, order, ends, with_clock=with_clock)
    v13_cum = np.cumsum(frame.r2_v13[order].astype(np.int64))
    val_cum = np.cumsum(frame.r2_valid[order].astype(np.int64))
    naive_share = np.full(ends.shape[0], np.nan)
    for t, end in enumerate(ends):
        den = int(val_cum[int(end) - 1])
        if den > 0:
            naive_share[t] = float(v13_cum[int(end) - 1]) / den
    out = [
        Series(order=order_name, variant="naive", k=None, share_13=naive_share, **table)
    ]
    for k, labels in labels_by_k.items():
        for variant in ("level", "swing"):
            share = _replay_variant(frame, labels, order, ends, variant)
            # Each variant gets its own table arrays so later edits cannot alias.
            copied = {key: val.copy() for key, val in table.items()}
            out.append(Series(order=order_name, variant=variant, k=int(k), share_13=share, **copied))
    level_1 = next((s for s in out if s.variant == "level" and s.k == 1), None)
    if level_1 is not None:
        gap = np.nanmax(np.abs(level_1.share_13 - naive_share))
        if np.isfinite(gap) and gap > 1e-8:
            raise RuntimeError(f"k=1 level diverges from the naive share by {gap}")
    return out


def check_cumulative(db_path, frame: SectionFrame) -> dict:
    """Match every receipt minute against ``cumulative`` / ``cumulative_vote``.

    Skipped when those tables are absent (synthetic fixtures) or the frame is
    a subsample. A mismatch means the arrival order is not the night replay.
    """
    from pathlib import Path

    from analysis.clustering.frame import FULL_SECTIONS, connect_readonly

    path = Path(db_path)
    if frame.n != FULL_SECTIONS:
        return {"status": "skipped", "reason": "frame is not the full extract"}
    conn = connect_readonly(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "cumulative" not in tables or "cumulative_vote" not in tables:
            return {"status": "skipped", "reason": "cumulative tables are absent"}
        reg_rows = conn.execute(
            """
            SELECT minute_utc, sections_in, registered_in
            FROM cumulative
            WHERE round = 2 AND clock = 'receipt'
            """
        ).fetchall()
        vote_rows = conn.execute(
            """
            SELECT minute_utc, candidate, votes
            FROM cumulative_vote
            WHERE round = 2 AND clock = 'receipt' AND candidate IN ('13', '22')
            """
        ).fetchall()
    finally:
        conn.close()

    official_reg = {m: (int(sections), int(registered)) for m, sections, registered in reg_rows}
    official_votes: dict[tuple[str, str], int] = {}
    for minute, cand, votes in vote_rows:
        official_votes[(minute, cand)] = int(votes)

    order = receipt_order(frame.receipt)
    ends = minute_ends(frame.receipt, order)
    v13 = np.cumsum(frame.r2_v13[order].astype(np.int64))
    v22 = np.cumsum(frame.r2_v22[order].astype(np.int64))
    reg = np.cumsum(frame.r2_registered[order].astype(np.int64))
    seen: set[str] = set()
    for end in ends:
        end_i = int(end)
        utc, _brt, _delta = clock_fields(frame.receipt[order[end_i - 1]])
        if not utc:
            continue
        seen.add(utc)
        if utc not in official_reg:
            return {"status": "mismatch", "minute": utc, "detail": "minute missing from cumulative"}
        sections, registered = official_reg[utc]
        got = (
            end_i,
            int(reg[end_i - 1]),
            int(v13[end_i - 1]),
            int(v22[end_i - 1]),
        )
        exp = (
            sections,
            registered,
            official_votes.get((utc, "13"), -1),
            official_votes.get((utc, "22"), -1),
        )
        if got != exp:
            return {
                "status": "mismatch",
                "minute": utc,
                "detail": f"got (sections, registered, v13, v22)={got}, cumulative={exp}",
            }
    missing = sorted(set(official_reg) - seen)
    if missing:
        return {"status": "mismatch", "minute": missing[0], "detail": f"{len(missing)} official minutes not in the replay"}
    return {"status": "ok", "minutes": len(seen)}

"""Municipality-level clustering for the 2026 runoff.

The unit is ``(uf, municipality_code)``. Round 1 enters only as a municipality
aggregate. A section's own Round 1 result is never matched to that section's
Round 2 result.

Ballots still arrive section by section. Two designs are scored on that same
arrival order:

live
    A municipality informs its cluster as soon as any of its sections has
    arrived. The cluster sees the arrived Round 2 votes only. Unarrived
    sections are imputed from the cluster, and the swing baseline is the
    municipality's Round 1 two-candidate share.

completion
    A municipality informs its cluster only when its last section has arrived,
    and then with its completed Round 2 total. Sections that have arrived in a
    still-incomplete municipality stay in the national total as real votes.
    They do not update the cluster.

In both designs the swing applied to an unarrived section is the cluster swing,
and the Round 1 baseline is the municipality aggregate. Level with k=1 on the
live design equals the raw section count, because every arrived vote informs
the single cluster.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from analysis.clustering.features import FeatureMatrix, _zscore
from analysis.clustering.frame import REGION_NAMES, UFS, SectionFrame
from analysis.clustering.replay import Series, _checkpoint_table, receipt_order


@dataclass
class MunTable:
    """One row per municipality, plus the section-to-municipality map."""

    section_mun: np.ndarray
    uf: np.ndarray
    region: np.ndarray
    n_sections: np.ndarray
    r1_v13: np.ndarray
    r1_v22: np.ndarray
    r1_other: np.ndarray
    r1_blank: np.ndarray
    r1_null: np.ndarray
    r1_registered: np.ndarray
    r1_tc: np.ndarray

    @property
    def n(self) -> int:
        return int(self.n_sections.shape[0])


def build_municipalities(frame: SectionFrame) -> MunTable:
    """Aggregate sections to ``(uf, municipality_code)``.

    ``frame.mun`` is the municipality-code factor. In this extract each code
    belongs to one UF, and the key stored for clustering is still the pair.
    """
    # Pair key: UF index and municipality-code factor. Unique codes make the
    # pair unique; the pair is what the aggregation groups on.
    key = frame.uf.astype(np.int64) * 1_000_000 + frame.mun.astype(np.int64)
    _uniq, section_mun = np.unique(key, return_inverse=True)
    section_mun = section_mun.astype(np.int32)
    m = int(section_mun.max()) + 1 if frame.n else 0

    def summed(values: np.ndarray) -> np.ndarray:
        return np.bincount(section_mun, weights=values.astype(np.float64), minlength=m)

    n_sections = np.bincount(section_mun, minlength=m).astype(np.int32)
    # UF and region are constant inside a municipality. Take the first section.
    uf = np.zeros(m, dtype=np.int16)
    region = np.zeros(m, dtype=np.int8)
    seen = np.zeros(m, dtype=bool)
    for i, mun in enumerate(section_mun):
        if not seen[mun]:
            uf[mun] = frame.uf[i]
            region[mun] = frame.region[i]
            seen[mun] = True
    r1_v13 = summed(frame.r1_v13)
    r1_v22 = summed(frame.r1_v22)
    den = r1_v13 + r1_v22
    r1_tc = np.full(m, np.nan)
    ok = den > 0
    r1_tc[ok] = r1_v13[ok] / den[ok]
    return MunTable(
        section_mun=section_mun,
        uf=uf,
        region=region,
        n_sections=n_sections,
        r1_v13=r1_v13,
        r1_v22=r1_v22,
        r1_other=summed(frame.r1_other),
        r1_blank=summed(frame.r1_blank),
        r1_null=summed(frame.r1_null),
        r1_registered=summed(frame.r1_registered),
        r1_tc=r1_tc,
    )


def build_municipality_features(
    table: MunTable,
    *,
    uf_weight: float = 0.45,
    region_weight: float = 0.60,
    extra: dict[str, np.ndarray] | None = None,
) -> FeatureMatrix:
    """Round 1 municipality features. One row per municipality, z-scored."""
    if uf_weight < 0 or region_weight < 0:
        raise ValueError("geography weights must be non-negative")
    n = table.n
    valid = table.r1_v13 + table.r1_v22 + table.r1_other
    ballots = valid + table.r1_blank + table.r1_null
    reg = table.r1_registered
    share13 = np.divide(table.r1_v13, valid, out=np.full(n, np.nan), where=valid > 0)
    share22 = np.divide(table.r1_v22, valid, out=np.full(n, np.nan), where=valid > 0)
    share_o = np.divide(table.r1_other, valid, out=np.full(n, np.nan), where=valid > 0)
    bn = np.divide(table.r1_blank + table.r1_null, ballots, out=np.full(n, np.nan), where=ballots > 0)
    turnout = np.divide(ballots, reg, out=np.full(n, np.nan), where=reg > 0)
    log_reg = np.full(n, np.nan)
    pos = reg > 0
    log_reg[pos] = np.log(reg[pos])
    continuous = [
        ("r1_share_13", share13),
        ("r1_share_22", share22),
        ("r1_share_other", share_o),
        ("r1_blank_null", bn),
        ("r1_turnout", turnout),
        ("log_electorate", log_reg),
    ]
    cols: list[np.ndarray] = []
    names: list[str] = []
    means: dict[str, float] = {}
    scales: dict[str, float] = {}
    for name, col in continuous:
        z, mu, sd = _zscore(col)
        cols.append(z)
        names.append(name)
        means[name] = mu
        scales[name] = sd
    for i, name in enumerate(REGION_NAMES):
        cols.append((table.region == i).astype(np.float64) * region_weight)
        names.append(f"region_{name}")
    for i, code in enumerate(UFS):
        cols.append((table.uf == i).astype(np.float64) * uf_weight)
        names.append(f"uf_{code}")
    if extra:
        for name, raw in extra.items():
            if name in names:
                raise ValueError(f"extra feature {name!r} collides with a built-in column")
            arr = np.asarray(raw, dtype=np.float64)
            if arr.shape != (n,):
                raise ValueError(f"extra feature {name!r} has shape {arr.shape}, expected {(n,)}")
            z, mu, sd = _zscore(arr)
            cols.append(z)
            names.append(name)
            means[name] = mu
            scales[name] = sd
    return FeatureMatrix(names=names, values=np.column_stack(cols), means=means, scales=scales)


def _cluster_rates(
    labels: np.ndarray,
    informing: np.ndarray,
    mun_v13: np.ndarray,
    mun_valid: np.ndarray,
    mun_reg: np.ndarray,
    mun_r1: np.ndarray,
    nat_share: float,
    nat_turn: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Cluster level, swing, and turnout from the municipalities that inform it."""
    k = int(labels.max()) + 1 if labels.size else 0
    share = np.full(k, nat_share)
    swing = np.full(k, np.nan)
    turn = np.full(k, nat_turn)
    if k == 0 or not np.any(informing):
        swing[:] = 0.0
        return share, swing, turn
    lab = labels[informing]
    v13 = np.bincount(lab, weights=mun_v13[informing], minlength=k)
    valid = np.bincount(lab, weights=mun_valid[informing], minlength=k)
    reg = np.bincount(lab, weights=mun_reg[informing], minlength=k)
    has = valid > 0
    share[has] = v13[has] / valid[has]
    ok_turn = has & (reg > 0)
    turn[ok_turn] = valid[ok_turn] / reg[ok_turn]
    finite = informing & np.isfinite(mun_r1) & (mun_valid > 0)
    nat_swing = 0.0
    if np.any(finite):
        w = mun_valid[finite]
        nat_swing = float(np.sum((mun_v13[finite] / w) * w) - np.sum(mun_r1[finite] * w)) / float(w.sum())
        # mun_v13/valid is the share; weighted by valid that is just mun_v13.
        lab_f = labels[finite]
        sw_v13 = np.bincount(lab_f, weights=mun_v13[finite], minlength=k)
        sw_valid = np.bincount(lab_f, weights=mun_valid[finite], minlength=k)
        sw_r1 = np.bincount(lab_f, weights=mun_r1[finite] * mun_valid[finite], minlength=k)
        ok = sw_valid > 0
        swing[ok] = (sw_v13[ok] - sw_r1[ok]) / sw_valid[ok]
    swing[~np.isfinite(swing)] = nat_swing
    return share, swing, turn


def forecast_municipality(
    *,
    variant: str,
    design: str,
    reported: np.ndarray,
    section_mun: np.ndarray,
    section_cluster: np.ndarray,
    mun_labels: np.ndarray,
    mun_n_sections: np.ndarray,
    mun_r1_tc: np.ndarray,
    r2_v13: np.ndarray,
    r2_valid: np.ndarray,
    r2_registered: np.ndarray,
) -> float:
    """National share of ballot 13 under one municipality design. Reference path for tests."""
    if variant == "naive":
        den = float(r2_valid[reported].sum())
        if den <= 0:
            return float("nan")
        return float(r2_v13[reported].sum()) / den
    if design not in ("live", "completion"):
        raise ValueError(f"unknown design {design!r}")
    m = mun_n_sections.shape[0]
    mun_v13 = np.bincount(section_mun[reported], weights=r2_v13[reported].astype(np.float64), minlength=m)
    mun_valid = np.bincount(section_mun[reported], weights=r2_valid[reported].astype(np.float64), minlength=m)
    mun_reg = np.bincount(section_mun[reported], weights=r2_registered[reported].astype(np.float64), minlength=m)
    mun_n = np.bincount(section_mun[reported], minlength=m)
    return _share_from_mun_state(
        variant=variant,
        design=design,
        reported=reported,
        section_mun=section_mun,
        section_cluster=section_cluster,
        mun_labels=mun_labels,
        mun_n_sections=mun_n_sections,
        mun_r1_tc=mun_r1_tc,
        r2_registered=r2_registered,
        mun_v13=mun_v13,
        mun_valid=mun_valid,
        mun_reg=mun_reg,
        mun_n=mun_n,
        arrived_v13=float(r2_v13[reported].sum()),
        arrived_valid=float(r2_valid[reported].sum()),
        arrived_reg=float(r2_registered[reported].sum()),
    )


def _share_from_mun_state(
    *,
    variant: str,
    design: str,
    reported: np.ndarray,
    section_mun: np.ndarray,
    section_cluster: np.ndarray,
    mun_labels: np.ndarray,
    mun_n_sections: np.ndarray,
    mun_r1_tc: np.ndarray,
    r2_registered: np.ndarray,
    mun_v13: np.ndarray,
    mun_valid: np.ndarray,
    mun_reg: np.ndarray,
    mun_n: np.ndarray,
    arrived_v13: float,
    arrived_valid: float,
    arrived_reg: float,
) -> float:
    if arrived_valid <= 0:
        return float("nan")
    nat_share = arrived_v13 / arrived_valid
    nat_turn = arrived_valid / arrived_reg if arrived_reg > 0 else 0.0
    if design == "live":
        informing = mun_valid > 0
    else:
        informing = (mun_n >= mun_n_sections) & (mun_valid > 0)
    share_c, swing_c, turn_c = _cluster_rates(
        mun_labels, informing, mun_v13, mun_valid, mun_reg, mun_r1_tc, nat_share, nat_turn
    )
    un = ~reported
    if not np.any(un):
        return nat_share
    lab = section_cluster[un]
    if variant == "level":
        pred = share_c[lab]
    elif variant == "swing":
        base = mun_r1_tc[section_mun[un]]
        pred = np.clip(base + swing_c[lab], 0.0, 1.0)
        miss = ~np.isfinite(base)
        if np.any(miss):
            pred = np.array(pred, copy=True)
            pred[miss] = share_c[lab[miss]]
    else:
        raise ValueError(f"unknown variant {variant!r}")
    ev = r2_registered[un].astype(np.float64) * turn_c[lab]
    den = arrived_valid + float(ev.sum())
    if den <= 0:
        return float("nan")
    return (arrived_v13 + float(np.dot(pred, ev))) / den


def replay_municipality(
    frame: SectionFrame,
    table: MunTable,
    labels_by_k: dict[int, np.ndarray],
    *,
    design: str,
    order_name: str,
    order: np.ndarray,
    ends: np.ndarray,
    with_clock: bool,
) -> list[Series]:
    """Naive series plus level and swing for each k, on one municipality design."""
    checkpoint = _checkpoint_table(frame, order, ends, with_clock=with_clock)
    v13_cum = np.cumsum(frame.r2_v13[order].astype(np.int64))
    val_cum = np.cumsum(frame.r2_valid[order].astype(np.int64))
    naive_share = np.full(ends.shape[0], np.nan)
    for t, end in enumerate(ends):
        den = int(val_cum[int(end) - 1])
        if den > 0:
            naive_share[t] = float(v13_cum[int(end) - 1]) / den
    out = [Series(order=order_name, variant="naive", k=None, share_13=naive_share, **checkpoint)]
    r2_valid = frame.r2_valid
    m = table.n
    for k, mun_labels in labels_by_k.items():
        section_cluster = mun_labels[table.section_mun]
        for variant in ("level", "swing"):
            mun_v13 = np.zeros(m)
            mun_valid = np.zeros(m)
            mun_reg = np.zeros(m)
            mun_n = np.zeros(m, dtype=np.int32)
            reported = np.zeros(frame.n, dtype=bool)
            arrived_v13 = 0.0
            arrived_valid = 0.0
            arrived_reg = 0.0
            shares = np.empty(ends.shape[0])
            prev = 0
            for t, end in enumerate(ends):
                idx = order[prev:int(end)]
                mun = table.section_mun[idx]
                mun_v13 += np.bincount(mun, weights=frame.r2_v13[idx].astype(np.float64), minlength=m)
                mun_valid += np.bincount(mun, weights=r2_valid[idx].astype(np.float64), minlength=m)
                mun_reg += np.bincount(mun, weights=frame.r2_registered[idx].astype(np.float64), minlength=m)
                mun_n += np.bincount(mun, minlength=m).astype(np.int32)
                reported[idx] = True
                arrived_v13 += float(frame.r2_v13[idx].sum())
                arrived_valid += float(r2_valid[idx].sum())
                arrived_reg += float(frame.r2_registered[idx].sum())
                prev = int(end)
                shares[t] = _share_from_mun_state(
                    variant=variant,
                    design=design,
                    reported=reported,
                    section_mun=table.section_mun,
                    section_cluster=section_cluster,
                    mun_labels=mun_labels,
                    mun_n_sections=table.n_sections,
                    mun_r1_tc=table.r1_tc,
                    r2_registered=frame.r2_registered,
                    mun_v13=mun_v13,
                    mun_valid=mun_valid,
                    mun_reg=mun_reg,
                    mun_n=mun_n,
                    arrived_v13=arrived_v13,
                    arrived_valid=arrived_valid,
                    arrived_reg=arrived_reg,
                )
            copied = {key: val.copy() for key, val in checkpoint.items()}
            out.append(Series(
                order=order_name, variant=variant, k=int(k), share_13=shares, **copied
            ))
    if design == "live":
        level_1 = next((s for s in out if s.variant == "level" and s.k == 1), None)
        if level_1 is not None:
            gap = float(np.nanmax(np.abs(level_1.share_13 - naive_share)))
            if np.isfinite(gap) and gap > 1e-8:
                raise RuntimeError(f"live k=1 level diverges from the naive share by {gap}")
    return out


def municipality_receipt_order(frame: SectionFrame) -> np.ndarray:
    return receipt_order(frame.receipt)

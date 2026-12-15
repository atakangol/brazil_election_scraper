"""Round 1 features for section clustering.

Continuous columns are z-scored (population mean and standard deviation).
Region and UF enter as dummy columns multiplied by fixed weights, so a change
of state moves a section by a modest distance next to a one-standard-deviation
political difference. Municipality enters as that municipality's Round 1
profile (valid-weighted share of ballot 13, and turnout), which is known
before Round 2 night.

``extra`` is the extension point for later numeric columns (census, income).
Each extra column is z-scored on its own and appended. Pass raw values; a
column that is already standard is left standard.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from analysis.clustering.frame import REGION_NAMES, UFS, SectionFrame


@dataclass
class FeatureMatrix:
    names: list[str]
    values: np.ndarray
    means: dict[str, float] = field(default_factory=dict)
    scales: dict[str, float] = field(default_factory=dict)


def _zscore(col: np.ndarray) -> tuple[np.ndarray, float, float]:
    out = np.asarray(col, dtype=np.float64).copy()
    bad = ~np.isfinite(out)
    finite = out[~bad]
    med = float(np.median(finite)) if finite.size else 0.0
    out[bad] = med
    mu = float(out.mean())
    sd = float(out.std())
    if sd < 1e-8:
        sd = 1.0
    return (out - mu) / sd, mu, sd


def _impute_with(target: np.ndarray, donor: np.ndarray) -> np.ndarray:
    out = np.asarray(target, dtype=np.float64).copy()
    bad = ~np.isfinite(out)
    out[bad] = donor[bad]
    return out


def build_feature_matrix(
    frame: SectionFrame,
    *,
    uf_weight: float = 0.45,
    region_weight: float = 0.60,
    extra: dict[str, np.ndarray] | None = None,
) -> FeatureMatrix:
    """Scaled feature matrix, one row per section, ready for k-means.

    Parameters
    ----------
    extra:
        Optional name → length-``n`` numeric array. Columns are z-scored and
        appended after geography. Names must not collide with built-in names.
    """
    if uf_weight < 0 or region_weight < 0:
        raise ValueError("geography weights must be non-negative")
    n = frame.n
    valid = frame.r1_valid.astype(np.float64)
    ballots = frame.r1_ballots.astype(np.float64)
    r1_reg = frame.r1_registered.astype(np.float64)

    share13 = np.divide(frame.r1_v13, valid, out=np.full(n, np.nan), where=valid > 0)
    share22 = np.divide(frame.r1_v22, valid, out=np.full(n, np.nan), where=valid > 0)
    share_o = np.divide(frame.r1_other, valid, out=np.full(n, np.nan), where=valid > 0)
    bn = np.divide(
        frame.r1_blank + frame.r1_null, ballots, out=np.full(n, np.nan), where=ballots > 0
    )
    turnout = np.divide(ballots, r1_reg, out=np.full(n, np.nan), where=r1_reg > 0)
    log_reg = np.full(n, np.nan)
    pos = r1_reg > 0
    log_reg[pos] = np.log(r1_reg[pos])

    mun = frame.mun.astype(np.int64, copy=False)
    kmun = int(mun.max()) + 1 if n else 0
    mv = np.bincount(mun, weights=valid, minlength=kmun)
    m13 = np.bincount(mun, weights=frame.r1_v13.astype(np.float64), minlength=kmun)
    mreg = np.bincount(mun, weights=r1_reg, minlength=kmun)
    mbal = np.bincount(mun, weights=ballots, minlength=kmun)
    mun_share = np.divide(m13[mun], mv[mun], out=np.full(n, np.nan), where=mv[mun] > 0)
    mun_turn = np.divide(mbal[mun], mreg[mun], out=np.full(n, np.nan), where=mreg[mun] > 0)

    # A section with no Round 1 valid votes takes its municipality's profile,
    # then the national median inside _zscore if the municipality is empty too.
    share13 = _impute_with(share13, mun_share)
    share22 = _impute_with(share22, 1.0 - mun_share)
    share_o = _impute_with(share_o, np.zeros(n))
    bn = _impute_with(bn, np.zeros(n))
    turnout = _impute_with(turnout, mun_turn)

    continuous = [
        ("r1_share_13", share13),
        ("r1_share_22", share22),
        ("r1_share_other", share_o),
        ("r1_blank_null", bn),
        ("r1_turnout", turnout),
        ("log_electorate", log_reg),
        ("mun_r1_share_13", mun_share),
        ("mun_r1_turnout", mun_turn),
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
        cols.append((frame.region == i).astype(np.float64) * region_weight)
        names.append(f"region_{name}")
    for i, code in enumerate(UFS):
        cols.append((frame.uf == i).astype(np.float64) * uf_weight)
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

    values = np.column_stack(cols) if cols else np.zeros((n, 0))
    return FeatureMatrix(names=names, values=values, means=means, scales=scales)

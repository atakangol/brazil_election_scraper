"""Universal ballot-box clustering.

Builds one numeric vector per station from any of:
  votes     the election's own contestant vote shares (+ turnout rate) - descriptive only,
            this leaks the result, so never use it inside a backtest
  features  the optional features.csv columns (demographics, geography, prior results...)
  prior     vote shares of another canonical election joined on station_id

then z-standardises the columns and runs k-means++ (numpy when installed, a pure
Python fallback otherwise). Stations without a vector get label None and callers
fall back to administrative strata.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from analysis.universal.schema import Election

try:  # optional acceleration
    import numpy as _np
except ImportError:  # pragma: no cover - exercised only without numpy
    _np = None


@dataclass
class ClusterResult:
    k: int
    source: str
    feature_names: list[str]
    labels: dict[str, int | None]
    inertia: float
    sizes: list[int]
    centers_raw: list[list[float]] = field(default_factory=list)
    n_without_vector: int = 0


# --------------------------------------------------------------------------- vectors
def vote_share_vectors(e: Election, *, min_share: float = 0.005, include_turnout: bool = True,
                       prefix: str = "") -> tuple[list[str], dict[str, list[float]]]:
    """Per-station vote shares of contestants above min_share nationally (+ turnout rate)."""
    shares = e.shares()
    keep = [cid for cid in e.contestant_ids if shares.get(cid, 0.0) >= min_share]
    names = [f"{prefix}share_{cid}" for cid in keep]
    have_turnout = sum(1 for s in e.stations if s["registered"] and s["turnout"] is not None)
    include_turnout = include_turnout and have_turnout >= 0.9 * max(1, len(e.stations))
    if include_turnout:
        names.append(f"{prefix}turnout_rate")
    vecs: dict[str, list[float]] = {}
    for s in e.stations:
        row = e.votes.get(s["station_id"], {})
        tot = sum(row.values())
        if tot <= 0:
            continue
        v = [row.get(cid, 0) / tot for cid in keep]
        if include_turnout:
            if not s["registered"] or s["turnout"] is None:
                continue
            v.append(min(1.5, s["turnout"] / s["registered"]))
        vecs[s["station_id"]] = v
    return names, vecs


def feature_vectors(e: Election, names: list[str] | None = None) -> tuple[list[str], dict[str, list[float]]]:
    names = list(names or e.feature_names)
    vecs = {}
    for sid, row in e.features.items():
        if all(n in row for n in names):
            vecs[sid] = [row[n] for n in names]
    return names, vecs


def prior_vectors(e: Election, prior: Election, *, min_share: float = 0.005) -> tuple[list[str], dict[str, list[float]]]:
    """Prior-election shares for stations of e that also exist in prior (same station_id)."""
    names, vecs = vote_share_vectors(prior, min_share=min_share, prefix=f"prior_{prior.slug}_")
    ids = set(e.station_ids)
    return names, {sid: v for sid, v in vecs.items() if sid in ids}


def prior_share_features(e: Election, prior: Election, *, min_share: float = 0.005) -> tuple[list[str], dict[str, dict[str, float]]]:
    """Same as prior_vectors but shaped for schema.write_election(features=...)."""
    names, vecs = prior_vectors(e, prior, min_share=min_share)
    return names, {sid: dict(zip(names, v)) for sid, v in vecs.items()}


def build_vectors(e: Election, source: str = "auto", prior: Election | None = None,
                  min_share: float = 0.005) -> tuple[str, list[str], dict[str, list[float]]]:
    if source == "auto":
        source = "prior" if prior is not None else ("features" if e.feature_names else "votes")
    if source == "votes":
        names, vecs = vote_share_vectors(e, min_share=min_share)
    elif source == "features":
        if not e.feature_names:
            raise ValueError(f"{e.label} has no features.csv")
        names, vecs = feature_vectors(e)
    elif source == "prior":
        if prior is None:
            raise ValueError("source='prior' needs a prior election")
        names, vecs = prior_vectors(e, prior, min_share=min_share)
    else:
        raise ValueError(f"unknown source {source!r}")
    return source, names, vecs


def standardize(rows: list[list[float]]) -> list[list[float]]:
    if not rows:
        return rows
    d = len(rows[0])
    means = [sum(r[j] for r in rows) / len(rows) for j in range(d)]
    sds = []
    for j in range(d):
        var = sum((r[j] - means[j]) ** 2 for r in rows) / len(rows)
        sds.append(math.sqrt(var) if var > 1e-18 else 1.0)
    return [[(r[j] - means[j]) / sds[j] for j in range(d)] for r in rows]


# --------------------------------------------------------------------------- k-means
def _kmeans_py(X: list[list[float]], k: int, rng: random.Random, max_iter: int) -> tuple[list[int], float]:
    n = len(X)

    def d2(a, b):
        return sum((x - y) ** 2 for x, y in zip(a, b))

    centers = [X[rng.randrange(n)]]
    dist = [d2(x, centers[0]) for x in X]
    while len(centers) < k:
        tot = sum(dist)
        if tot <= 0:
            centers.append(X[rng.randrange(n)])
        else:
            r, acc = rng.random() * tot, 0.0
            for i, w in enumerate(dist):
                acc += w
                if acc >= r:
                    centers.append(X[i])
                    break
        dist = [min(dist[i], d2(X[i], centers[-1])) for i in range(n)]
    labels = [0] * n
    for _ in range(max_iter):
        new = [min(range(k), key=lambda c: d2(x, centers[c])) for x in X]
        if new == labels and _:
            break
        labels = new
        for c in range(k):
            members = [X[i] for i in range(n) if labels[i] == c]
            if members:
                centers[c] = [sum(col) / len(members) for col in zip(*members)]
    inertia = sum(d2(X[i], centers[labels[i]]) for i in range(n))
    return labels, inertia


def _kmeans_np(X, k: int, rng: random.Random, max_iter: int):
    np = _np
    Xa = np.asarray(X, dtype=float)
    n = Xa.shape[0]
    idx = [rng.randrange(n)]
    dist = ((Xa - Xa[idx[0]]) ** 2).sum(1)
    while len(idx) < k:
        tot = dist.sum()
        if tot <= 0:
            nxt = rng.randrange(n)
        else:
            nxt = int(np.searchsorted(np.cumsum(dist), rng.random() * tot))
            nxt = min(nxt, n - 1)
        idx.append(nxt)
        dist = np.minimum(dist, ((Xa - Xa[nxt]) ** 2).sum(1))
    C = Xa[idx].copy()
    labels = None
    for _ in range(max_iter):
        D = ((Xa[:, None, :] - C[None, :, :]) ** 2).sum(2)
        new = D.argmin(1)
        if labels is not None and (new == labels).all():
            break
        labels = new
        for c in range(k):
            m = labels == c
            if m.any():
                C[c] = Xa[m].mean(0)
    D = ((Xa[:, None, :] - C[None, :, :]) ** 2).sum(2)
    labels = D.argmin(1)
    return [int(x) for x in labels], float(D[np.arange(n), labels].sum())


def kmeans(X: list[list[float]], k: int, *, seed: int = 0, n_init: int = 4, max_iter: int = 100,
           use_numpy: bool | None = None) -> tuple[list[int], float]:
    if not X:
        return [], 0.0
    k = max(1, min(k, len(X)))
    use_np = (_np is not None) if use_numpy is None else (use_numpy and _np is not None)
    best: tuple[list[int], float] | None = None
    for i in range(n_init):
        rng = random.Random(seed * 1000 + i)
        res = _kmeans_np(X, k, rng, max_iter) if use_np else _kmeans_py(X, k, rng, max_iter)
        if best is None or res[1] < best[1]:
            best = res
    return best  # type: ignore[return-value]


def cluster_election(e: Election, k: int = 10, *, source: str = "auto", prior: Election | None = None,
                     seed: int = 0, min_share: float = 0.005, n_init: int = 4) -> ClusterResult:
    source, names, vecs = build_vectors(e, source, prior, min_share)
    ids = [sid for sid in e.station_ids if sid in vecs]
    raw = [vecs[sid] for sid in ids]
    labels_list, inertia = kmeans(standardize(raw), k, seed=seed, n_init=n_init)
    kk = (max(labels_list) + 1) if labels_list else 0
    labels: dict[str, int | None] = {sid: None for sid in e.station_ids}
    sizes = [0] * kk
    sums = [[0.0] * len(names) for _ in range(kk)]
    for sid, lab, v in zip(ids, labels_list, raw):
        labels[sid] = lab
        sizes[lab] += 1
        for j, x in enumerate(v):
            sums[lab][j] += x
    centers = [[x / sizes[c] if sizes[c] else 0.0 for x in sums[c]] for c in range(kk)]
    return ClusterResult(k=kk, source=source, feature_names=names, labels=labels, inertia=inertia,
                         sizes=sizes, centers_raw=centers, n_without_vector=len(e.stations) - len(ids))


def format_clusters(e: Election, res: ClusterResult, top: int = 3) -> str:
    out = [f"Clusters {e.label}: k={res.k} source={res.source} features={len(res.feature_names)} "
           f"stations_clustered={len(e.stations) - res.n_without_vector:,} without_vector={res.n_without_vector:,} "
           f"inertia={res.inertia:,.0f}"]
    by_id = e.by_id()
    for c in range(res.k):
        members = [sid for sid, lab in res.labels.items() if lab == c]
        reg = sum(by_id[s]["registered"] or 0 for s in members)
        tot: dict[str, int] = {}
        for s in members:
            for cid, v in e.votes.get(s, {}).items():
                tot[cid] = tot.get(cid, 0) + v
        tv = sum(tot.values()) or 1
        lead = sorted(tot.items(), key=lambda kv: -kv[1])[:top]
        admin = {}
        for s in members:
            admin[by_id[s]["admin1_name"]] = admin.get(by_id[s]["admin1_name"], 0) + 1
        top_admin = max(admin.items(), key=lambda kv: kv[1])[0] if admin else ""
        out.append(f"  c{c:02d} n={res.sizes[c]:5,} registered={reg:9,}  "
                   + ", ".join(f"{e.contestant_name(cid)} {v / tv:.1%}" for cid, v in lead)
                   + f"  | most common admin1: {top_admin}")
    return "\n".join(out)

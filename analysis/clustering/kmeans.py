"""Chunked k-means++.

Distances are ``||x||^2 + ||c||^2 - 2 x·c``, computed in row chunks, so the
full (n × k) distance matrix is never allocated. That matters at n ≈ 500,000
and k = 500. Empty clusters are reseeded to the farthest point and Lloyd
continues. k = 1 returns a single cluster without iterating.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

CHUNK = 32_768


@dataclass
class KMeansResult:
    labels: np.ndarray
    inertia: float
    n_iter: int
    n_init: int
    k: int


def default_n_init(k: int) -> int:
    if k <= 1:
        return 1
    if k <= 10:
        return 8
    if k <= 25:
        return 5
    if k <= 100:
        return 3
    return 2


def _dist2_one(X: np.ndarray, center: np.ndarray) -> np.ndarray:
    out = np.empty(X.shape[0], dtype=np.float64)
    c = np.asarray(center, dtype=np.float64)
    for i in range(0, X.shape[0], CHUNK):
        d = X[i:i + CHUNK] - c
        out[i:i + CHUNK] = np.einsum("ij,ij->i", d, d)
    return out


def _assign(X: np.ndarray, C: np.ndarray) -> tuple[np.ndarray, float, np.ndarray]:
    n = X.shape[0]
    labels = np.empty(n, dtype=np.int32)
    mind2 = np.empty(n, dtype=np.float64)
    x2 = np.einsum("ij,ij->i", X, X)
    c2 = np.einsum("ij,ij->i", C, C)
    inertia = 0.0
    for i in range(0, n, CHUNK):
        sl = slice(i, min(i + CHUNK, n))
        d2 = x2[sl, None] + c2[None, :] - 2.0 * (X[sl] @ C.T)
        np.maximum(d2, 0.0, out=d2)
        lab = np.argmin(d2, axis=1)
        labels[sl] = lab.astype(np.int32, copy=False)
        md = d2[np.arange(d2.shape[0]), lab]
        mind2[sl] = md
        inertia += float(md.sum())
    return labels, inertia, mind2


def _update(X: np.ndarray, labels: np.ndarray, k: int) -> np.ndarray:
    d = X.shape[1]
    C = np.zeros((k, d), dtype=np.float64)
    counts = np.bincount(labels, minlength=k)
    for c in range(k):
        if counts[c]:
            C[c] = X[labels == c].mean(axis=0)
    return C


def _kmeans_pp(X: np.ndarray, k: int, rng: np.random.Generator) -> np.ndarray:
    n = X.shape[0]
    first = int(rng.integers(0, n))
    centers = [X[first].copy()]
    closest = _dist2_one(X, centers[0])
    for _ in range(1, k):
        total = float(closest.sum())
        if not np.isfinite(total) or total <= 0:
            nxt = int(rng.integers(0, n))
        else:
            target = float(rng.random()) * total
            nxt = int(np.searchsorted(np.cumsum(closest), target, side="left"))
            nxt = min(nxt, n - 1)
        centers.append(X[nxt].copy())
        closest = np.minimum(closest, _dist2_one(X, centers[-1]))
    return np.vstack(centers)


def _lloyd(
    X: np.ndarray, C: np.ndarray, max_iter: int
) -> tuple[np.ndarray, float, int]:
    k = C.shape[0]
    prev: np.ndarray | None = None
    labels = np.zeros(X.shape[0], dtype=np.int32)
    inertia = 0.0
    for it in range(1, max_iter + 1):
        labels, inertia, mind2 = _assign(X, C)
        counts = np.bincount(labels, minlength=k)
        empty = np.flatnonzero(counts == 0)
        if prev is not None and empty.size == 0 and np.array_equal(labels, prev):
            return labels, float(inertia), it
        prev = labels.copy()
        C = _update(X, labels, k)
        for c in empty:
            far = int(np.argmax(mind2))
            C[c] = X[far]
            mind2[far] = -1.0
    labels, inertia, _mind2 = _assign(X, C)
    return labels, float(inertia), max_iter


def kmeans(
    X: np.ndarray,
    k: int,
    *,
    seed: int = 0,
    n_init: int | None = None,
    max_iter: int = 40,
) -> KMeansResult:
    X = np.asarray(X, dtype=np.float64)
    if X.ndim != 2:
        raise ValueError("X must be a 2-d array")
    n = X.shape[0]
    if n == 0:
        raise ValueError("X is empty")
    k = int(max(1, min(k, n)))
    if k == 1:
        mu = X.mean(axis=0)
        inertia = float(((X - mu) ** 2).sum())
        return KMeansResult(np.zeros(n, dtype=np.int32), inertia, 0, 1, 1)
    if n_init is None:
        n_init = default_n_init(k)
    n_init = max(1, int(n_init))
    best: tuple[float, np.ndarray, int] | None = None
    for i in range(n_init):
        rng = np.random.default_rng(seed + i * 10007)
        C = _kmeans_pp(X, k, rng)
        labels, inertia, n_iter = _lloyd(X, C, max_iter)
        if best is None or inertia < best[0]:
            best = (inertia, labels, n_iter)
    assert best is not None
    return KMeansResult(best[1], best[0], best[2], n_init, k)

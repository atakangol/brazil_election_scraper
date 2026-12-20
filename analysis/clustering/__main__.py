"""Cluster Round 1 sections and replay the 2026 presidential runoff.

The night database is opened read-only. Charts, CSV, and the write-up go to
``--out`` (default ``analysis/clustering_results``).

    python -m analysis.clustering
    python -m analysis.clustering --unit municipality
    python -m analysis.clustering --k 1 10 25 --max-sections 8000 --orders receipt
    python -m analysis.clustering --rebuild-report
    python -m analysis.clustering --unit municipality --rebuild-report
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from analysis.clustering.features import build_feature_matrix
from analysis.clustering.frame import (
    ensure_db,
    load_frame,
    subsample_frame,
)
from analysis.clustering.kmeans import default_n_init, kmeans
from analysis.clustering.replay import (
    check_cumulative,
    fraction_ends,
    minute_ends,
    receipt_order,
    replay,
)
from analysis.clustering.report import rebuild, render, write_curves

HERE = Path(__file__).resolve().parents[1]
DEFAULT_DB = HERE / "night.sqlite"
DEFAULT_OUT = HERE / "clustering_results"
DEFAULT_K = (1, 5, 10, 25, 50, 100, 250, 500)
DEFAULT_MUN_K = (1, 5, 10, 20, 50, 100, 250, 500)
DEFAULT_MUN_OUT = DEFAULT_OUT / "municipality"


def log(*args: object) -> None:
    print(*args, flush=True)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m analysis.clustering",
        description=(
            "Forecast the 2026 runoff by clustering sections on Round 1 and "
            "replaying Round 2 in TSE receipt order. The night database is read-only."
        ),
    )
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help="night sqlite (opened read-only)")
    p.add_argument("--unit", choices=("section", "municipality"), default="section")
    p.add_argument("--out", type=Path, default=None, help="directory for CSV, PNG, and RESULTS.md")
    p.add_argument("--k", type=int, nargs="+", default=None)
    p.add_argument("--orders", nargs="+", choices=("receipt", "random"), default=["receipt", "random"])
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--max-sections", type=int, default=None, help="development subsample, drawn after the full-file checks")
    p.add_argument("--uf-weight", type=float, default=0.45)
    p.add_argument("--region-weight", type=float, default=0.60)
    p.add_argument("--n-init", type=int, default=None, help="k-means restarts (default depends on k)")
    p.add_argument("--max-iter", type=int, default=40)
    p.add_argument("--random-step", type=float, default=0.25, help="registered-voter step, in percentage points, for random order")
    p.add_argument("--rebuild-report", action="store_true", help="redraw charts and RESULTS.md from curves and run_meta.json")
    return p


def _guard_output(out: Path, db: Path) -> None:
    if out.suffix in {".sqlite", ".sqlite3"} or out.resolve() == db.resolve():
        raise SystemExit("refusing to write results onto a database file")


def _cluster_profile(frame, labels: np.ndarray) -> dict:
    k = int(labels.max()) + 1
    den = (frame.r1_v13 + frame.r1_v22).astype(np.float64)
    num = frame.r1_v13.astype(np.float64)
    dsum = np.bincount(labels, weights=den, minlength=k)
    nsum = np.bincount(labels, weights=num, minlength=k)
    share = np.full(k, np.nan)
    ok = dsum > 0
    share[ok] = nsum[ok] / dsum[ok]
    sizes = np.bincount(labels, minlength=k)
    finite = share[np.isfinite(share)]
    return {
        "size_min": int(sizes.min()) if sizes.size else 0,
        "size_median": float(np.median(sizes)) if sizes.size else 0.0,
        "size_max": int(sizes.max()) if sizes.size else 0,
        "r1_share_min": None if finite.size == 0 else float(finite.min()),
        "r1_share_max": None if finite.size == 0 else float(finite.max()),
        "empty_clusters": int((sizes == 0).sum()),
    }


def _k1_gap(series) -> float:
    gaps = []
    for order in {s.order for s in series}:
        naive = next((s for s in series if s.order == order and s.variant == "naive"), None)
        level = next((s for s in series if s.order == order and s.variant == "level" and s.k == 1), None)
        if naive is None or level is None:
            continue
        gaps.append(float(np.nanmax(np.abs(naive.share_13 - level.share_13))))
    return max(gaps) if gaps else float("nan")


def _run_municipality(args: argparse.Namespace) -> int:
    """Cluster municipalities and replay both the live and the completion designs."""
    from analysis.clustering.kmeans import default_n_init, kmeans
    from analysis.clustering.municipality import (
        build_municipalities,
        build_municipality_features,
        replay_municipality,
    )
    from analysis.clustering.municipality_report import render_municipality, write_comparison
    from analysis.clustering.replay import fraction_ends, minute_ends, receipt_order
    from analysis.clustering.report import write_curves

    if any(k < 1 for k in args.k):
        raise SystemExit("--k values must be >= 1")
    if args.max_sections is not None:
        raise SystemExit("--max-sections is a section-level subsample; municipality runs use the loaded frame")
    args.k = list(dict.fromkeys(args.k))
    ensure_db(args.db)
    size_before = args.db.stat().st_size
    sidecars = [Path(str(args.db) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    sidecars_before = {path: path.exists() for path in sidecars}

    t0 = time.perf_counter()
    log(f"loading {args.db}")
    frame, info = load_frame(args.db)
    log(
        f"  {info['n_sections']:,} sections, roll {info['registered']:,}, "
        f"missing receipts {info['n_missing_receipt']:,}, {info['totals_check']}"
    )
    checked = check_cumulative(args.db, frame)
    log(f"  cumulative check: {checked['status']}")
    if checked["status"] == "mismatch":
        raise SystemExit(f"receipt replay does not match cumulative: {checked}")

    table = build_municipalities(frame)
    log(f"  {table.n:,} municipalities keyed by (uf, municipality_code)")
    features = build_municipality_features(
        table, uf_weight=args.uf_weight, region_weight=args.region_weight
    )
    if not np.isfinite(features.values).all():
        raise SystemExit("municipality feature matrix has non-finite values")
    base_inertia = float(((features.values - features.values.mean(axis=0)) ** 2).sum())

    labels_by_k: dict[int, np.ndarray] = {}
    fits = []
    for k in args.k:
        n_init = args.n_init if args.n_init is not None else default_n_init(k)
        log(f"k-means k={k} (restarts={n_init})")
        started = time.perf_counter()
        result = kmeans(features.values, k, seed=args.seed, n_init=n_init, max_iter=args.max_iter)
        elapsed = time.perf_counter() - started
        labels_by_k[int(result.k)] = result.labels
        sizes = np.bincount(result.labels, minlength=result.k)
        den = table.r1_v13 + table.r1_v22
        dsum = np.bincount(result.labels, weights=den, minlength=result.k)
        nsum = np.bincount(result.labels, weights=table.r1_v13, minlength=result.k)
        share = np.full(result.k, np.nan)
        ok = dsum > 0
        share[ok] = nsum[ok] / dsum[ok]
        finite = share[np.isfinite(share)]
        fits.append({
            "k": int(result.k),
            "inertia": result.inertia,
            "inertia_ratio": result.inertia / base_inertia if base_inertia else float("nan"),
            "n_iter": result.n_iter,
            "n_init": result.n_init,
            "seconds": round(elapsed, 2),
            "size_min": int(sizes.min()),
            "size_median": float(np.median(sizes)),
            "size_max": int(sizes.max()),
            "r1_share_min": None if finite.size == 0 else float(finite.min()),
            "r1_share_max": None if finite.size == 0 else float(finite.max()),
        })
        log(f"  sizes {int(sizes.min()):,}–{int(sizes.max()):,}, {elapsed:.1f}s")

    live: list = []
    completion: list = []
    orders = []
    if "receipt" in args.orders:
        order = receipt_order(frame.receipt)
        ends = minute_ends(frame.receipt, order)
        orders.append(("receipt", order, ends, True))
    if "random" in args.orders:
        order = np.random.default_rng(args.seed).permutation(frame.n)
        ends = fraction_ends(frame.r2_registered, order, args.random_step)
        orders.append(("random", order, ends, False))
    for order_name, order, ends, with_clock in orders:
        log(f"replaying {order_name}: live and completion")
        live.extend(replay_municipality(
            frame, table, labels_by_k, design="live",
            order_name=order_name, order=order, ends=ends, with_clock=with_clock,
        ))
        completion.extend(replay_municipality(
            frame, table, labels_by_k, design="completion",
            order_name=order_name, order=order, ends=ends, with_clock=with_clock,
        ))
        log(f"  {len(ends):,} checkpoints")

    den_r1 = float(table.r1_v13.sum() + table.r1_v22.sum())
    final = float(frame.r2_v13.sum()) / float(frame.r2_valid.sum())
    meta = {
        "unit": "municipality",
        "primary_design": "live",
        "n_sections": info["n_sections"],
        "n_municipalities": table.n,
        "registered": info["registered"],
        "r2_v13": info["r2_v13"],
        "r2_v22": info["r2_v22"],
        "final_share_13": final,
        "r1_tc_share_13": float(table.r1_v13.sum()) / den_r1 if den_r1 else float("nan"),
        "totals_check": info["totals_check"],
        "cumulative_check": checked,
        "feature_names": features.names,
        "uf_weight": args.uf_weight,
        "region_weight": args.region_weight,
        "seed": args.seed,
        "ks": [fit["k"] for fit in fits],
        "orders": list(args.orders),
        "max_iter": args.max_iter,
        "random_step": args.random_step,
        "fits": fits,
        "seconds": round(time.perf_counter() - t0, 1),
        "no_section_r1_match": True,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    for design_name, series in (("live", live), ("completion", completion)):
        prefix = "" if design_name == "live" else "completion_"
        for order_name in ("receipt", "random"):
            rows = [s for s in series if s.order == order_name]
            if rows:
                write_curves(args.out / f"curves_{prefix}{order_name}.csv", rows)
    (args.out / "run_meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    log("writing charts and RESULTS.md")
    render_municipality(args.out, live, completion, meta)
    comparison = write_comparison(DEFAULT_OUT, args.out)
    if comparison is not None:
        log(f"comparison {comparison}")

    if args.db.stat().st_size != size_before:
        raise SystemExit("night database size changed")
    for path, existed in sidecars_before.items():
        if path.exists() and not existed:
            raise SystemExit(f"a sidecar appeared next to the night database: {path}")
    log(f"done in {meta['seconds']:.0f}s → {args.out / 'RESULTS.md'}")
    log(f"night database unchanged ({size_before:,} bytes)")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.out is None:
        args.out = DEFAULT_MUN_OUT if args.unit == "municipality" else DEFAULT_OUT
    if args.k is None:
        args.k = list(DEFAULT_MUN_K if args.unit == "municipality" else DEFAULT_K)
    _guard_output(args.out, args.db)
    if args.unit == "municipality" and args.out.resolve() == DEFAULT_OUT.resolve():
        raise SystemExit(
            "refusing to write municipality results over the section-level output directory"
        )
    if args.rebuild_report:
        if args.unit == "municipality":
            from analysis.clustering.municipality_report import rebuild_municipality
            rebuild_municipality(args.out)
        else:
            rebuild(args.out)
        log(f"rebuilt {args.out / 'RESULTS.md'}")
        return 0
    if args.unit == "municipality":
        return _run_municipality(args)
    if any(k < 1 for k in args.k):
        raise SystemExit("--k values must be >= 1")
    args.k = list(dict.fromkeys(args.k))
    ensure_db(args.db)
    size_before = args.db.stat().st_size
    sidecars = [Path(str(args.db) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    sidecars_before = {path: path.exists() for path in sidecars}

    t0 = time.perf_counter()
    log(f"loading {args.db}")
    frame, info = load_frame(args.db)
    log(
        f"  {info['n_sections']:,} sections, roll {info['registered']:,}, "
        f"missing receipts {info['n_missing_receipt']:,}, {info['totals_check']}"
    )
    checked = check_cumulative(args.db, frame)
    log(f"  cumulative check: {checked['status']}" + (f" ({checked.get('minutes', checked.get('reason', ''))})" if checked["status"] != "mismatch" else ""))
    if checked["status"] == "mismatch":
        raise SystemExit(f"receipt replay does not match cumulative: {checked}")
    if args.max_sections is not None:
        frame, info = subsample_frame(frame, info, args.max_sections, args.seed)
        log(f"  subsampled to {frame.n:,} sections")

    den_r1 = int(frame.r1_v13.sum()) + int(frame.r1_v22.sum())
    r1_tc = float(frame.r1_v13.sum()) / den_r1 if den_r1 else float("nan")
    final = float(frame.r2_v13.sum()) / float(frame.r2_valid.sum())
    log(f"  ballot 13 final share {final:.6%}, Round 1 two-candidate share {r1_tc:.6%}")

    log("building features")
    features = build_feature_matrix(
        frame, uf_weight=args.uf_weight, region_weight=args.region_weight
    )
    log(f"  {features.values.shape[1]} columns, {features.values.shape[0]:,} rows")
    if not np.isfinite(features.values).all():
        raise SystemExit("feature matrix has non-finite values")
    base_inertia = float(((features.values - features.values.mean(axis=0)) ** 2).sum())

    labels_by_k: dict[int, np.ndarray] = {}
    fits = []
    for k in args.k:
        n_init = args.n_init if args.n_init is not None else default_n_init(k)
        log(f"k-means k={k} (restarts={n_init})")
        started = time.perf_counter()
        result = kmeans(
            features.values, k, seed=args.seed, n_init=n_init, max_iter=args.max_iter
        )
        profile = _cluster_profile(frame, result.labels)
        elapsed = time.perf_counter() - started
        labels_by_k[int(result.k)] = result.labels
        fits.append({
            "k": int(result.k),
            "k_requested": int(k),
            "inertia": result.inertia,
            "inertia_ratio": result.inertia / base_inertia if base_inertia else float("nan"),
            "n_iter": result.n_iter,
            "n_init": result.n_init,
            "seconds": round(elapsed, 2),
            **profile,
        })
        ratio = result.inertia / base_inertia if base_inertia else float("nan")
        share_txt = (
            f", R1 share {profile['r1_share_min']:.1%}–{profile['r1_share_max']:.1%}"
            if profile["r1_share_min"] is not None
            else ""
        )
        log(
            f"  inertia {result.inertia:,.0f} ({ratio:.3f} of total), "
            f"sizes {profile['size_min']:,}–{profile['size_max']:,}{share_txt}, {elapsed:.1f}s"
        )

    series = []
    if "receipt" in args.orders:
        log("replaying receipt order")
        order = receipt_order(frame.receipt)
        ends = minute_ends(frame.receipt, order)
        series.extend(replay(
            frame, labels_by_k, order_name="receipt", order=order, ends=ends, with_clock=True
        ))
        log(f"  {len(ends):,} minutes")
    if "random" in args.orders:
        log("replaying one random order")
        order = np.random.default_rng(args.seed).permutation(frame.n)
        ends = fraction_ends(frame.r2_registered, order, args.random_step)
        series.extend(replay(
            frame, labels_by_k, order_name="random", order=order, ends=ends, with_clock=False
        ))
        log(f"  {len(ends):,} checkpoints")

    meta = {
        "n_sections": info["n_sections"],
        "n_sections_full": info.get("n_sections_full", info["n_sections"]),
        "subsampled": info["subsampled"],
        "n_missing_receipt": info["n_missing_receipt"],
        "n_missing_r1": info["n_missing_r1"],
        "n_roll_changed": info["n_roll_changed"],
        "n_municipalities": info["n_municipalities"],
        "registered": info["registered"],
        "r2_v13": info["r2_v13"],
        "r2_v22": info["r2_v22"],
        "r2_valid": info["r2_valid"],
        "final_share_13": final,
        "r1_tc_share_13": r1_tc,
        "full_file": info["full_file"],
        "totals_check": info["totals_check"],
        "cumulative_check": checked,
        "feature_names": features.names,
        "uf_weight": args.uf_weight,
        "region_weight": args.region_weight,
        "seed": args.seed,
        "ks": [fit["k"] for fit in fits],
        "orders": list(args.orders),
        "max_iter": args.max_iter,
        "random_step": args.random_step,
        "fits": fits,
        "k1_level_max_abs_diff": _k1_gap(series),
        "seconds": round(time.perf_counter() - t0, 1),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    if any(s.order == "receipt" for s in series):
        write_curves(args.out / "curves_receipt.csv", [s for s in series if s.order == "receipt"])
    if any(s.order == "random" for s in series):
        write_curves(args.out / "curves_random.csv", [s for s in series if s.order == "random"])
    (args.out / "run_meta.json").write_text(
        json.dumps(meta, indent=1), encoding="utf-8"
    )
    log("writing charts and RESULTS.md")
    render(args.out, series, meta)

    size_after = args.db.stat().st_size
    if size_after != size_before:
        raise SystemExit(f"night database size changed ({size_before} -> {size_after})")
    for path, existed in sidecars_before.items():
        if path.exists() and not existed:
            raise SystemExit(f"a sidecar appeared next to the night database: {path}")
    log(f"done in {meta['seconds']:.0f}s → {args.out / 'RESULTS.md'}")
    log(f"night database unchanged ({size_after:,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

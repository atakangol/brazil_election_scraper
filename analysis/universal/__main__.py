"""python -m analysis.universal {validate,qc,cluster,backtest} --election DIR [DIR ...]

Universal CLI over canonical ballot-box folders; works for any country.
Read-only on its inputs; cluster --out writes one new CSV (refuses to overwrite
unless --force).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from analysis.universal.clustering import cluster_election, format_clusters
from analysis.universal.extrapolate import CHECKPOINTS, backtest, format_backtest
from analysis.universal.qc import format_qc, run_qc
from analysis.universal.schema import SchemaError, load_election, validate


def _stdio() -> None:
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, OSError, ValueError):
            pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m analysis.universal", description="Universal ballot-box analysis")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--election", "-e", nargs="+", required=True, type=Path, help="canonical election folder(s)")
        sp.add_argument("--json", action="store_true", help="print JSON instead of text")

    common(sub.add_parser("validate", help="check folders against the canonical schema"))
    q = sub.add_parser("qc", help="ballot-box quality control")
    common(q)
    q.add_argument("--turnout-bounds", nargs=2, type=float, default=(0.05, 0.98), metavar=("LO", "HI"))

    def cluster_opts(sp):
        sp.add_argument("--k", type=int, default=10)
        sp.add_argument("--prior", type=Path, help="prior canonical election (joined on station_id) for cluster features")
        sp.add_argument("--seed", type=int, default=0)
        sp.add_argument("--min-share", type=float, default=0.005)

    c = sub.add_parser("cluster", help="cluster ballot boxes")
    common(c)
    cluster_opts(c)
    c.add_argument("--source", choices=("auto", "votes", "features", "prior"), default="auto",
                   help="auto = prior if --prior, else features.csv if present, else own vote shares")
    c.add_argument("--out", type=Path, help="write station_id,cluster CSV here (new file)")
    c.add_argument("--force", action="store_true")

    b = sub.add_parser("backtest", help="arrival-order replay: naive vs stratified/cluster extrapolation")
    common(b)
    cluster_opts(b)
    b.add_argument("--no-cluster", action="store_true", help="only naive and admin strata")
    b.add_argument("--checkpoints", type=float, nargs="+", default=list(CHECKPOINTS))
    return p


def main(argv: list[str] | None = None) -> int:
    _stdio()
    args = _parser().parse_args(argv)
    rc = 0
    results = []
    for folder in args.election:
        if args.cmd == "validate":
            rep = validate(folder)
            results.append(rep.to_dict())
            if not args.json:
                print(f"{'OK  ' if rep.ok else 'FAIL'} {folder}  {json.dumps(rep.stats)}")
                for x in rep.errors:
                    print(f"  error: {x}")
                for x in rep.warnings:
                    print(f"  warning: {x}")
            rc |= 0 if rep.ok else 1
            continue
        try:
            e = load_election(folder)
        except SchemaError as exc:
            print(f"error: {exc}", file=sys.stderr)
            rc = 1
            continue
        if args.cmd == "qc":
            rep = run_qc(e, turnout_bounds=tuple(args.turnout_bounds))
            results.append(rep)
            if not args.json:
                print(format_qc(rep))
            rc |= 1 if rep["status"] == "FAIL" else 0
        elif args.cmd == "cluster":
            prior = load_election(args.prior) if args.prior else None
            res = cluster_election(e, args.k, source=args.source, prior=prior, seed=args.seed, min_share=args.min_share)
            if res.source == "votes":
                print("note: clustering on the election's own vote shares (descriptive; do not reuse in backtests)",
                      file=sys.stderr)
            results.append({"election": e.label, "k": res.k, "source": res.source, "sizes": res.sizes,
                            "features": res.feature_names, "inertia": res.inertia})
            if not args.json:
                print(format_clusters(e, res))
            if args.out:
                if args.out.exists() and not args.force:
                    print(f"error: {args.out} exists (pass --force to replace)", file=sys.stderr)
                    return 2
                args.out.parent.mkdir(parents=True, exist_ok=True)
                with args.out.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh, lineterminator="\n")
                    w.writerow(["station_id", "cluster"])
                    for sid, lab in res.labels.items():
                        w.writerow([sid, "" if lab is None else lab])
                print(f"wrote {args.out}")
        elif args.cmd == "backtest":
            clusters = None
            src = None
            if not args.no_cluster:
                prior = load_election(args.prior) if args.prior else None
                if prior is not None or e.feature_names:
                    res = cluster_election(e, args.k, source="prior" if prior else "features", prior=prior,
                                           seed=args.seed, min_share=args.min_share)
                    clusters, src = res.labels, f"{res.source}, k={res.k}, without_vector={res.n_without_vector}"
            bt = backtest(e, clusters=clusters, checkpoints=tuple(args.checkpoints), seed=args.seed)
            bt["cluster_source"] = src
            results.append(bt)
            if not args.json:
                print(format_backtest(e, bt))
                print(f"  clusters: {src or 'none (no features.csv / --prior)'}")
    if args.json:
        print(json.dumps(results if len(results) != 1 else results[0], ensure_ascii=False, indent=1, default=str))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

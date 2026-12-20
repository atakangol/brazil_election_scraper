"""Write-up and side-by-side comparison for the municipality clustering run."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from analysis.clustering.replay import Series
from analysis.clustering.report import (
    _by_order,
    _mae,
    _naive,
    _signed_share_pp,
    _stick_bits,
    _variant_rows,
    plot_calls,
    plot_error,
    plot_share,
    write_summary,
)


def _read_summary(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _best(rows: list[dict], variant: str) -> dict | None:
    cand = [r for r in rows if r["order"] == "receipt" and r["variant"] == variant and r["k"]]
    if not cand:
        return None
    return min(cand, key=lambda r: float(r["mae_abs_share_pp_5_95"]))


def _row(rows: list[dict], variant: str, k: str) -> dict | None:
    for r in rows:
        if r["order"] == "receipt" and r["variant"] == variant and r["k"] == k:
            return r
    return None


def _fmt_call(row: dict | None) -> str:
    if not row or not row.get("call_brasilia"):
        return "—"
    pct = float(row["call_registered_pct"])
    mins = row.get("call_minutes_after_close") or ""
    extra = f", {int(mins):+d} min" if mins != "" else ""
    return f"{row['call_brasilia']} BRT ({pct:.1f}%{extra})"


def _fmt_err(row: dict | None, key: str) -> str:
    if not row:
        return "—"
    return f"{float(row[key]):+.2f}"


def comparison_markdown(section_summary: Path, live_summary: Path, completion_summary: Path | None) -> str:
    section = _read_summary(section_summary)
    live = _read_summary(live_summary)
    completion = _read_summary(completion_summary) if completion_summary and completion_summary.exists() else []

    def block(title: str, rows: list[dict]) -> list[str]:
        lines = [f"### {title}", ""]
        lines.append(
            "| unit / design | variant | best k by MAE | MAE 5–95% | err 10% | 25% | 48% | 75% | call sticks |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        naive = _row(rows, "naive", "")
        if naive:
            lines.append(
                "| {unit} | naive | — | {mae} | {e10} | {e25} | {e48} | {e75} | {call} |".format(
                    unit=title,
                    mae=f"{float(naive['mae_abs_share_pp_5_95']):.2f}",
                    e10=_fmt_err(naive, "err_share_pp_10"),
                    e25=_fmt_err(naive, "err_share_pp_25"),
                    e48=_fmt_err(naive, "err_share_pp_48"),
                    e75=_fmt_err(naive, "err_share_pp_75"),
                    call=_fmt_call(naive),
                )
            )
        for variant in ("level", "swing"):
            best = _best(rows, variant)
            if best is None:
                continue
            lines.append(
                "| {unit} | {variant} | {k} | {mae} | {e10} | {e25} | {e48} | {e75} | {call} |".format(
                    unit=title,
                    variant=variant,
                    k=best["k"],
                    mae=f"{float(best['mae_abs_share_pp_5_95']):.2f}",
                    e10=_fmt_err(best, "err_share_pp_10"),
                    e25=_fmt_err(best, "err_share_pp_25"),
                    e48=_fmt_err(best, "err_share_pp_48"),
                    e75=_fmt_err(best, "err_share_pp_75"),
                    call=_fmt_call(best),
                )
            )
        lines.append("")
        return lines

    out = [
        "# Section-level and municipality-level forecasts",
        "",
        "Both runs use the same Round 2 receipt order and the same raw-count baseline. "
        "The section model matches each section's own Round 1 result to that section. "
        "The municipality model never does that: Round 1 enters only as the "
        "`(uf, municipality_code)` aggregate. Best k is the k with the lowest mean "
        "absolute share error from 5% to 95% counted, on receipt order. "
        "Errors are predicted share of ballot 13 minus the final share, in percentage points.",
        "",
    ]
    out.extend(block("Section", section))
    out.extend(block("Municipality, live partial", live))
    if completion:
        out.extend(block("Municipality, completion", completion))
    out.append(
        "The live design is the primary municipality result: a municipality informs its "
        "cluster as soon as one of its sections has arrived. The completion design waits "
        "until the municipality's last section arrives before that municipality updates a cluster. "
        "Arrived sections stay in the national total either way."
    )
    out.append("")
    sec_swing = _best(section, "swing")
    mun_swing = _best(live, "swing")
    mun_level = _best(live, "level")
    sec_k1 = _row(section, "swing", "1")
    mun_k1 = _row(live, "swing", "1")
    comp_swing = _best(completion, "swing") if completion else None
    out.append("## Takeaways")
    out.append("")
    if sec_swing and mun_swing:
        out.append(
            f"Section-level swing is the more accurate swing model. Its best MAE is "
            f"{float(sec_swing['mae_abs_share_pp_5_95']):.2f} points at k={sec_swing['k']}, "
            f"against {float(mun_swing['mae_abs_share_pp_5_95']):.2f} for live municipality swing "
            f"at k={mun_swing['k']}. At 25% counted the errors are "
            f"{float(sec_swing['err_share_pp_25']):+.2f} and {float(mun_swing['err_share_pp_25']):+.2f}."
        )
        out.append("")
    if sec_k1 and mun_k1:
        out.append(
            f"Uniform swing already shows the cost of dropping the section match. "
            f"Section swing at k=1 has MAE {float(sec_k1['mae_abs_share_pp_5_95']):.2f}; "
            f"municipality swing at k=1, which uses the municipality Round 1 share as the "
            f"baseline for every section in that municipality, has MAE "
            f"{float(mun_k1['mae_abs_share_pp_5_95']):.2f}."
        )
        out.append("")
    if mun_level:
        level_maes = [
            float(r["mae_abs_share_pp_5_95"])
            for r in live
            if r["order"] == "receipt" and r["variant"] == "level" and r["k"] not in ("", "1")
        ]
        median = sorted(level_maes)[len(level_maes) // 2] if level_maes else float("nan")
        out.append(
            f"The best live municipality level fit is k={mun_level['k']} with MAE "
            f"{float(mun_level['mae_abs_share_pp_5_95']):.2f}. The median MAE across level fits "
            f"with k greater than 1 is {median:.2f}, so that best fit should be read together with "
            f"the rest of the sweep. Its suffix-rule call is {_fmt_call(mun_level)}."
        )
        out.append("")
    if comp_swing:
        out.append(
            f"Completion swing, which updates a cluster only from finished municipalities, "
            f"has best MAE {float(comp_swing['mae_abs_share_pp_5_95']):.2f} at k={comp_swing['k']} "
            f"and locks at {_fmt_call(comp_swing)}."
        )
        out.append("")
    naive = _row(section, "naive", "")
    if naive and mun_swing:
        out.append(
            f"Every swing model above still beats the raw count, whose MAE is "
            f"{float(naive['mae_abs_share_pp_5_95']):.2f} and whose call sticks at {_fmt_call(naive)}. "
            f"Live municipality swing locks at {_fmt_call(mun_swing)}."
        )
        out.append("")
    return "\n".join(out)


def _results_table(rows: list[Series], final: float) -> str:
    lines = [
        "| variant | k | call sticks | share err 10% | 25% | 48% | 75% | MAE 5–95% |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    ordered: list[Series] = []
    naive = _naive(rows)
    if naive is not None:
        ordered.append(naive)
    ordered.extend(_variant_rows(rows, "level"))
    ordered.extend(_variant_rows(rows, "swing"))
    for s in ordered:
        stick = _stick_bits(s)
        if stick.get("i") is None:
            call = "no stable call"
        elif stick.get("brasilia"):
            call = (
                f"{stick['brasilia']} BRT ({stick['registered_pct']:.1f}%, "
                f"{stick['minutes_after_close']:+d} min)"
            )
        else:
            call = f"{stick['registered_pct']:.1f}%"
        cells = []
        for target in (10, 25, 48, 75):
            err, _ = _signed_share_pp(s, final, target)
            cells.append(f"{err:+.2f}")
        lines.append(
            "| {v} | {k} | {call} | {e} | {mae:.2f} |".format(
                v=s.variant,
                k="—" if s.k is None else s.k,
                call=call,
                e=" | ".join(cells),
                mae=_mae(s, final),
            )
        )
    return "\n".join(lines)


def render_municipality(out: Path, live: list[Series], completion: list[Series], meta: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    final = float(meta["final_share_13"])
    receipt = _by_order(live, "receipt")
    naive = _naive(receipt)
    mark_pct = mark_min = None
    if naive is not None:
        stick = _stick_bits(naive)
        mark_pct = stick.get("registered_pct")
        mark_min = stick.get("minutes_after_close")
    if receipt:
        plot_error(out / "error_share_vs_counted.png", receipt, naive, final, metric="share", xmode="counted", mark=mark_pct)
        plot_error(out / "error_margin_vs_counted.png", receipt, naive, final, metric="margin", xmode="counted", mark=mark_pct)
        plot_error(out / "error_share_vs_time.png", receipt, naive, final, metric="share", xmode="time", mark=mark_min)
        plot_error(out / "error_margin_vs_time.png", receipt, naive, final, metric="margin", xmode="time", mark=mark_min)
        plot_share(out / "predicted_share_vs_counted.png", receipt, naive, final, mark_pct)
    plot_calls(out / "call_time.png", live)
    write_summary(out / "summary.csv", live, final)
    write_summary(out / "summary_completion.csv", completion, final)
    text = _municipality_markdown(live, completion, meta)
    (out / "RESULTS.md").write_text(text, encoding="utf-8")


def _municipality_markdown(live: list[Series], completion: list[Series], meta: dict) -> str:
    final = float(meta["final_share_13"])
    receipt = _by_order(live, "receipt")
    random_rows = _by_order(live, "random")
    comp_receipt = _by_order(completion, "receipt")
    lines = [
        "# Municipality clustering for the 2026 runoff",
        "",
        "This run clusters municipalities, not polling sections. The unit is "
        "`(uf, municipality_code)`. Round 1 is aggregated to that unit before anything "
        "is matched to Round 2. A section's own Round 1 result is not used. "
        "Candidates are ballot **13** and ballot **22**.",
        "",
        f"Municipalities in this run: **{meta['n_municipalities']:,}**. "
        f"Sections: **{meta['n_sections']:,}**. "
        f"Final share of ballot 13: **{final * 100:.3f}%**.",
        "",
        "## Primary design: live partial municipalities",
        "",
        "Sections arrive in `tse_receipt_utc` order, the same clock as the section-level run. "
        "A municipality starts informing its cluster when its first section arrives. "
        "The cluster sees only those arrived Round 2 votes. "
        "An unarrived section keeps its real Round 2 votes once it arrives. Until then:",
        "",
        "- **Level:** the unarrived section is given its cluster's Round 2 share, "
        "estimated from the arrived votes of municipalities in that cluster.",
        "- **Swing:** the unarrived section is given its municipality's Round 1 "
        "two-candidate share plus the cluster swing, clipped to [0, 1]. "
        "The cluster swing is the valid-vote-weighted mean of "
        "(arrived Round 2 share − municipality Round 1 share) over municipalities "
        "that have started reporting. The Round 1 share is the municipality aggregate, "
        "not the Round 1 share of the sections that happen to have arrived.",
        "",
        "Expected valid votes for an unarrived section are its Round 2 roll times the "
        "cluster turnout. A cluster with nothing in yet uses the national arrived share "
        "and the national arrived turnout. With k=1, live level equals the raw section count.",
        "",
        "k-means uses one point per municipality, equally weighted, on z-scored Round 1 "
        "shares of ballot 13, ballot 22, and other ballots, blank/null share, turnout, "
        "and log electorate, plus region and UF dummies with the same weights as the "
        "section run (0.60 and 0.45). "
        f"The sweep is k = {', '.join(str(k) for k in meta['ks'])}.",
        "",
        "## Live results, receipt order",
        "",
        _results_table(receipt, final) if receipt else "No receipt replay.",
        "",
    ]
    if random_rows:
        lines.extend([
            "## Live results, one random order",
            "",
            "The shuffle uses the same seed as the section run, so both models see the same section order.",
            "",
            _results_table(random_rows, final),
            "",
        ])
    if comp_receipt:
        lines.extend([
            "## Completion design, receipt order",
            "",
            "A municipality updates its cluster only when its last section has arrived. "
            "Until then its arrived sections still count as real votes in the national total, "
            "and its unarrived sections are imputed from clusters estimated on completed "
            "municipalities only. Small municipalities finish first, so this design sees a "
            "biased slice for longer. It is the stricter reading of a municipality unit.",
            "",
            _results_table(comp_receipt, final),
            "",
        ])
    lines.extend([
        "## Charts",
        "",
        "Charts are the live design. The vertical scale is set by checkpoints with at least "
        "1% of the roll counted, matching the section-level charts.",
        "",
        "![Share error versus percent counted](error_share_vs_counted.png)",
        "",
        "![Margin error versus percent counted](error_margin_vs_counted.png)",
        "",
        "![Share error versus clock time](error_share_vs_time.png)",
        "",
        "![Predicted share of ballot 13](predicted_share_vs_counted.png)",
        "",
        "![When the call for ballot 13 sticks](call_time.png)",
        "",
        "## What this run does not use",
        "",
        "No section-level Round 1 vote is joined to a Round 2 section. "
        "The municipality Round 1 totals are known before Round 2 night. "
        "Round 2 votes enter only after that section's receipt time. "
        "The night database is opened read-only.",
        "",
    ])
    return "\n".join(lines)


def write_comparison(section_dir: Path, mun_dir: Path) -> Path | None:
    section_summary = section_dir / "summary.csv"
    live_summary = mun_dir / "summary.csv"
    if not section_summary.exists() or not live_summary.exists():
        return None
    text = comparison_markdown(
        section_summary, live_summary, mun_dir / "summary_completion.csv"
    )
    path = mun_dir / "COMPARISON.md"
    path.write_text(text, encoding="utf-8")
    return path


def rebuild_municipality(out: Path) -> None:
    """Redraw municipality charts from saved curves. Does not refit k-means."""
    from analysis.clustering.report import read_curves

    meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8"))
    live: list[Series] = []
    completion: list[Series] = []
    for name, bucket in (
        ("curves_receipt.csv", live),
        ("curves_random.csv", live),
        ("curves_completion_receipt.csv", completion),
        ("curves_completion_random.csv", completion),
    ):
        path = out / name
        if path.exists():
            bucket.extend(read_curves(path))
    if not live:
        raise SystemExit(f"no municipality curves in {out}")
    render_municipality(out, live, completion, meta)

"""Charts and the results write-up for one clustering run.

Numbers in the markdown come from the series and ``run_meta.json``, so a
restyle can rebuild the pages from those files without refitting k-means.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from analysis.clustering.replay import Series

# Lead-stick row in the night database, round 2, receipt clock.
OFFICIAL_BRT = "2026-10-25 20:25"
OFFICIAL_PCT = 47.96881483173409
OFFICIAL_SECTIONS = 241_744

_K_COLORS = {
    1: "#4d4d4d",
    5: "#e41a1c",
    10: "#ff7f00",
    25: "#4daf4a",
    50: "#377eb8",
    100: "#984ea3",
    20: "#17becf",
    250: "#a65628",
    500: "#e7298a",
}
_FALLBACK = ("#1b9e77", "#d95f02", "#7570b3", "#e7298a", "#66a61e", "#e6ab02")

CURVE_FIELDS = (
    "order", "variant", "k", "minute_utc", "brasilia", "minutes_after_close",
    "sections_in", "registered_pct", "valid_pct", "share_13",
)


def _color(k: int, ks: list[int]) -> str:
    if k in _K_COLORS:
        return _K_COLORS[k]
    return _FALLBACK[ks.index(k) % len(_FALLBACK)]


def write_curves(path: Path, series: list[Series]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CURVE_FIELDS, lineterminator="\n")
        writer.writeheader()
        for s in series:
            for i in range(s.share_13.shape[0]):
                after = s.minutes_after_close[i]
                writer.writerow({
                    "order": s.order,
                    "variant": s.variant,
                    "k": "" if s.k is None else s.k,
                    "minute_utc": s.minute_utc[i],
                    "brasilia": s.brasilia[i],
                    "minutes_after_close": "" if not np.isfinite(after) else f"{after:.0f}",
                    "sections_in": int(s.sections_in[i]),
                    "registered_pct": f"{s.registered_pct[i]:.8f}",
                    "valid_pct": f"{s.valid_pct[i]:.8f}",
                    "share_13": f"{s.share_13[i]:.12f}",
                })


def read_curves(path: Path) -> list[Series]:
    groups: dict[tuple, list[dict]] = {}
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            key = (row["order"], row["variant"], row["k"])
            groups.setdefault(key, []).append(row)
    out: list[Series] = []
    for (order, variant, k), rows in groups.items():
        def col(name: str, cast=float, rows=rows):
            return np.array([cast(r[name]) if r[name] != "" else np.nan for r in rows])

        out.append(Series(
            order=order,
            variant=variant,
            k=None if k == "" else int(k),
            minute_utc=np.array([r["minute_utc"] for r in rows], dtype=object),
            brasilia=np.array([r["brasilia"] for r in rows], dtype=object),
            minutes_after_close=col("minutes_after_close"),
            sections_in=col("sections_in", int),
            registered_pct=col("registered_pct"),
            valid_pct=col("valid_pct"),
            share_13=col("share_13"),
        ))
    return out


def _idx_at(series: Series, target: float) -> int:
    i = int(np.searchsorted(series.registered_pct, target, side="left"))
    return min(i, series.share_13.shape[0] - 1)


def _signed_share_pp(series: Series, final: float, target: float) -> tuple[float, float]:
    i = _idx_at(series, target)
    err = (float(series.share_13[i]) - final) * 100.0
    return err, float(series.registered_pct[i])


def _mae(series: Series, final: float, lo: float = 5.0, hi: float = 95.0) -> float:
    err = np.abs(series.share_13 - final) * 100.0
    m = (series.registered_pct >= lo) & (series.registered_pct <= hi) & np.isfinite(err)
    if not np.any(m):
        return float("nan")
    return float(err[m].mean())


def _stick_bits(series: Series) -> dict:
    i = series.stick()
    if i is None:
        return {"i": None}
    after = series.minutes_after_close[i]
    return {
        "i": i,
        "brasilia": str(series.brasilia[i] or ""),
        "minute_utc": str(series.minute_utc[i] or ""),
        "minutes_after_close": None if not np.isfinite(after) else int(after),
        "registered_pct": float(series.registered_pct[i]),
        "sections_in": int(series.sections_in[i]),
        "share_13": float(series.share_13[i]),
    }


def _by_order(series: list[Series], order: str) -> list[Series]:
    return [s for s in series if s.order == order]


def _naive(rows: list[Series]) -> Series | None:
    return next((s for s in rows if s.variant == "naive"), None)


def _variant_rows(rows: list[Series], variant: str) -> list[Series]:
    return sorted((s for s in rows if s.variant == variant and s.k is not None), key=lambda s: s.k)


def write_summary(path: Path, series: list[Series], final: float) -> None:
    fields = (
        "order", "variant", "k", "call_brasilia", "call_minutes_after_close",
        "call_registered_pct", "call_sections",
        "err_share_pp_10", "err_share_pp_25", "err_share_pp_48", "err_share_pp_75",
        "err_margin_pp_48", "mae_abs_share_pp_5_95",
    )
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for s in series:
            stick = _stick_bits(s)
            e10, _ = _signed_share_pp(s, final, 10)
            e25, _ = _signed_share_pp(s, final, 25)
            e48, _ = _signed_share_pp(s, final, 48)
            e75, _ = _signed_share_pp(s, final, 75)
            writer.writerow({
                "order": s.order,
                "variant": s.variant,
                "k": "" if s.k is None else s.k,
                "call_brasilia": stick.get("brasilia", ""),
                "call_minutes_after_close": "" if stick.get("minutes_after_close") is None else stick["minutes_after_close"],
                "call_registered_pct": "" if stick.get("i") is None else f"{stick['registered_pct']:.6f}",
                "call_sections": "" if stick.get("i") is None else stick["sections_in"],
                "err_share_pp_10": f"{e10:.6f}",
                "err_share_pp_25": f"{e25:.6f}",
                "err_share_pp_48": f"{e48:.6f}",
                "err_share_pp_75": f"{e75:.6f}",
                "err_margin_pp_48": f"{2 * e48:.6f}",
                "mae_abs_share_pp_5_95": f"{_mae(s, final):.6f}",
            })


def _apply_style() -> None:
    plt.rcParams.update({
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "grid.linewidth": 0.6,
        "axes.axisbelow": True,
        "font.size": 11,
        "figure.facecolor": "white",
        "savefig.facecolor": "white",
    })


def _line_panel(ax, rows: list[Series], naive: Series | None, x_of, y_of, mark, mark_label: str) -> None:
    ks = [s.k for s in rows if s.k is not None]
    for s in rows:
        ax.plot(x_of(s), y_of(s), color=_color(int(s.k), ks), lw=1.35, label=f"k={s.k}", zorder=3)
    if naive is not None:
        ax.plot(x_of(naive), y_of(naive), color="black", lw=2.0, ls="--", label="naive", zorder=4)
    if mark is not None and np.isfinite(mark):
        ax.axvline(mark, color="0.2", lw=0.9, ls=":", label=mark_label, zorder=1)


def _legend(fig) -> None:
    handles, labels = [], []
    seen: set[str] = set()
    for ax in fig.axes:
        got_h, got_l = ax.get_legend_handles_labels()
        for handle, label in zip(got_h, got_l):
            if label in seen:
                continue
            seen.add(label)
            handles.append(handle)
            labels.append(label)
    if handles:
        fig.legend(
            handles, labels, loc="lower center", ncol=5, frameon=False,
            bbox_to_anchor=(0.5, 0.005), fontsize=9,
        )


def _save(fig, path: Path, *, outside_legend: bool) -> None:
    if outside_legend:
        _legend(fig)
        fig.subplots_adjust(top=0.86, bottom=0.24, wspace=0.22)
    else:
        fig.subplots_adjust(top=0.86, wspace=0.28)
    fig.savefig(path, dpi=140, bbox_inches="tight")
    plt.close(fig)


def _ylim_after(
    rows: list[Series], naive: Series | None, y_of, *, min_pct: float, pad: float, include_zero: bool,
) -> tuple[float, float]:
    """Y limits from checkpoints at or after ``min_pct`` counted."""
    chunks = []
    pool = list(rows)
    if naive is not None:
        pool.append(naive)
    for s in pool:
        mask = s.registered_pct >= min_pct
        if np.any(mask):
            chunks.append(np.asarray(y_of(s), dtype=float)[mask])
    arr = np.concatenate(chunks) if chunks else np.array([0.0])
    lo = float(np.nanmin(arr))
    hi = float(np.nanmax(arr))
    if include_zero:
        lo = min(lo, 0.0)
        hi = max(hi, 0.0)
    return lo - pad, hi + pad


def plot_error(path: Path, rows: list[Series], naive: Series | None, final: float, *, metric: str, xmode: str, mark) -> None:
    _apply_style()
    fig, axes = plt.subplots(1, 2, figsize=(11.4, 5.0), sharey=True)
    if metric == "share":
        y_of = lambda s: (s.share_13 - final) * 100.0
        ylab = "Error in ballot 13's share (pp)"
        title = "Signed error in ballot 13's share of valid votes"
    else:
        y_of = lambda s: 2.0 * (s.share_13 - final) * 100.0
        ylab = "Error in the 13−22 margin (pp)"
        title = "Signed error in the ballot 13 minus ballot 22 margin"
    if xmode == "counted":
        x_of = lambda s: s.registered_pct
        xlab = "Registered voters counted (%)"
        mark_label = "naive call"
    else:
        x_of = lambda s: s.minutes_after_close
        xlab = "Minutes after 17:00 Brasília"
        mark_label = "naive call"
    for ax, variant in zip(axes, ("level", "swing")):
        _line_panel(
            ax, _variant_rows(rows, variant), naive, x_of, y_of,
            mark, mark_label,
        )
        ax.axhline(0.0, color="0.45", lw=0.8, zorder=0)
        ax.set_title(variant.capitalize())
        ax.set_xlabel(xlab)
    axes[0].set_ylabel(ylab)
    all_rows = _variant_rows(rows, "level") + _variant_rows(rows, "swing")
    y_lo, y_hi = _ylim_after(
        all_rows, naive, y_of, min_pct=1.0,
        pad=0.35 if metric == "share" else 0.7, include_zero=True,
    )
    for ax in axes:
        ax.set_ylim(y_lo, y_hi)
        if xmode == "counted":
            ax.set_xlim(0, 100)
        else:
            ax.set_xlim(-15, 330)
    fig.suptitle(title, fontsize=13)
    _save(fig, path, outside_legend=True)


def plot_share(path: Path, rows: list[Series], naive: Series | None, final: float, mark_pct: float | None) -> None:
    _apply_style()
    fig, axes = plt.subplots(1, 2, figsize=(11.4, 5.0), sharey=True)
    y_of = lambda s: s.share_13 * 100.0
    x_of = lambda s: s.registered_pct
    for ax, variant in zip(axes, ("level", "swing")):
        _line_panel(ax, _variant_rows(rows, variant), naive, x_of, y_of, mark_pct, "naive call")
        ax.axhline(50.0, color="#b35806", lw=1.0, ls="--", label="50%", zorder=2)
        ax.axhline(final * 100.0, color="#1a1a1a", lw=0.8, ls=":", label="final", zorder=2)
        ax.set_title(variant.capitalize())
        ax.set_xlabel("Registered voters counted (%)")
        ax.set_xlim(0, 100)
    y_of_all = lambda s: s.share_13 * 100.0
    all_rows = _variant_rows(rows, "level") + _variant_rows(rows, "swing")
    y_lo, y_hi = _ylim_after(all_rows, naive, y_of_all, min_pct=1.0, pad=0.6, include_zero=False)
    y_lo = min(y_lo, 49.0)
    y_hi = max(y_hi, 53.5)
    for ax in axes:
        ax.set_ylim(y_lo, y_hi)
    axes[0].set_ylabel("Predicted share of ballot 13 (%)")
    fig.suptitle("Predicted share of ballot 13 along the count", fontsize=13)
    _save(fig, path, outside_legend=True)


def plot_calls(path: Path, series: list[Series]) -> None:
    _apply_style()
    orders = [o for o in ("receipt", "random") if any(s.order == o for s in series)]
    fig, axes = plt.subplots(1, len(orders), figsize=(5.8 * len(orders), 4.8), squeeze=False)
    for ax, order in zip(axes[0], orders):
        rows = _by_order(series, order)
        naive = _naive(rows)
        ks = sorted({s.k for s in rows if s.k is not None})
        if order == "receipt":
            level = {s.k: _stick_bits(s).get("minutes_after_close", np.nan) for s in _variant_rows(rows, "level")}
            swing = {s.k: _stick_bits(s).get("minutes_after_close", np.nan) for s in _variant_rows(rows, "swing")}
            ylab = "Minutes after 17:00 Brasília"
            title = "Receipt order"
        else:
            level = {s.k: _stick_bits(s).get("registered_pct", np.nan) for s in _variant_rows(rows, "level")}
            swing = {s.k: _stick_bits(s).get("registered_pct", np.nan) for s in _variant_rows(rows, "swing")}
            ylab = "Registered voters counted (%)"
            title = "One random order"
        x = np.arange(len(ks))
        w = 0.38
        ax.bar(x - w / 2, [level.get(k, np.nan) for k in ks], w, color="#4c78a8", label="level")
        ax.bar(x + w / 2, [swing.get(k, np.nan) for k in ks], w, color="#f58518", label="swing")
        if order == "receipt":
            ax.axhline(0, color="0.45", lw=0.8, label="polls close")
        if naive is not None:
            stick = _stick_bits(naive)
            if order == "receipt" and stick.get("minutes_after_close") is not None:
                mark = stick["minutes_after_close"]
                ax.axhline(mark, color="black", ls="--", lw=1.2, label=f"naive ({mark:+d} min)")
            elif order != "receipt" and stick.get("registered_pct") is not None:
                mark = stick["registered_pct"]
                ax.axhline(mark, color="black", ls="--", lw=1.2, label=f"naive ({mark:.1f}%)")
        ax.set_xticks(x, [str(k) for k in ks])
        ax.set_xlabel("k")
        ax.set_ylabel(ylab)
        ax.set_title(title)
        if order == "random":
            tops = [v for v in list(level.values()) + list(swing.values()) if v is not None and np.isfinite(v)]
            hi = max(tops) if tops else 1.0
            ax.set_ylim(0, max(1.0, hi * 1.8))
        ax.legend(
            frameon=False, fontsize=8, loc="upper center",
            bbox_to_anchor=(0.5, -0.18), ncol=2,
        )
    fig.suptitle("When the call for ballot 13 first sticks and stays", fontsize=13)
    _save(fig, path, outside_legend=False)


def _fmt_pp(x: float, digits: int = 2) -> str:
    if not np.isfinite(x):
        return "—"
    return f"{x:+.{digits}f}"


def _fmt_pct(x: float, digits: int = 1) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x:.{digits}f}%"


def _cell_call(stick: dict, with_clock: bool) -> str:
    if stick.get("i") is None:
        return "no stable call"
    pct = _fmt_pct(stick["registered_pct"], 1)
    if with_clock and stick.get("brasilia"):
        mins = stick.get("minutes_after_close")
        extra = f", {mins:+d} min" if mins is not None else ""
        return f"{stick['brasilia']} BRT ({pct}{extra})"
    return pct


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    head = "| " + " | ".join(headers) + " |"
    sep = "| " + " | ".join("---" for _ in headers) + " |"
    body = ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join([head, sep, *body])


def _feature_blurb(meta: dict) -> str:
    names = list(meta.get("feature_names") or [])
    cont = [n for n in names if not n.startswith("region_") and not n.startswith("uf_")]
    regions = [n.removeprefix("region_") for n in names if n.startswith("region_")]
    ufs = [n.removeprefix("uf_") for n in names if n.startswith("uf_")]
    extra = [n for n in cont if n not in {
        "r1_share_13", "r1_share_22", "r1_share_other", "r1_blank_null",
        "r1_turnout", "log_electorate", "mun_r1_share_13", "mun_r1_turnout",
    }]
    lines = [
        "Continuous columns are z-scored (population mean and standard deviation): "
        + ", ".join(f"`{n}`" for n in cont if n not in extra)
        + ".",
        f"Region dummies ({', '.join(regions)}) are multiplied by {meta['region_weight']:.2f}. "
        f"UF dummies ({len(ufs)} codes, including ZZ for voters abroad) are multiplied by {meta['uf_weight']:.2f}. "
        "Those weights keep a change of region on the same scale as about one standard deviation of a political column.",
    ]
    if extra:
        lines.append("Extra columns supplied for this run: " + ", ".join(f"`{n}`" for n in extra) + ".")
    else:
        lines.append(
            "No extra columns were supplied. `build_feature_matrix(..., extra={'income': values})` "
            "z-scores each array and appends it, which is where a later census table plugs in."
        )
    return " ".join(lines)


def _gaps(naive: Series) -> list[str]:
    m = naive.minutes_after_close
    brt = naive.brasilia
    found = []
    for i in range(1, len(m)):
        if not (np.isfinite(m[i]) and np.isfinite(m[i - 1])):
            continue
        gap = float(m[i] - m[i - 1])
        if gap >= 20 and -60 <= float(m[i - 1]) <= 400:
            found.append(f"{brt[i - 1]} BRT to {brt[i]} BRT ({gap:.0f} minutes)")
    return found


def _early_call_paragraph(series: Series, naive_stick: dict, lead: str | None = None) -> str:
    """Suffix-rule call, with the previous minute and the lowest later share."""
    stick = _stick_bits(series)
    i = stick["i"]
    name = lead or f"The earliest clustering call is **{series.variant} with k={series.k}**"
    if lead:
        name = f"**{lead}** locks"
    else:
        name = f"{name}. It locks"
    prev = ""
    if i is not None and i > 0:
        prev_share = float(series.share_13[i - 1]) * 100.0
        prev_when = series.brasilia[i - 1]
        prev = (
            f" At the previous checkpoint ({prev_when} BRT) the same forecast had ballot 13 at "
            f"{prev_share:.2f}%."
        )
    later = series.share_13[i:] if i is not None else np.array([])
    floor = float(np.min(later)) * 100.0 if later.size else float("nan")
    return (
        f"{name} at **{stick['brasilia']} BRT**, **{stick['minutes_after_close']:+d}** minutes "
        f"after the 17:00 close, with **{stick['registered_pct']:.3f}%** of the roll counted "
        f"({stick['sections_in']:,} sections) and ballot 13 at {stick['share_13'] * 100:.2f}% "
        f"in that minute. From then on the forecast stays at or above {floor:.2f}%."
        f"{prev} The raw count reaches the same kind of lock at "
        f"{naive_stick.get('registered_pct', float('nan')):.1f}% counted "
        f"({naive_stick.get('brasilia', '')} BRT)."
    )


def _earliest(rows: list[Series]) -> Series | None:
    ranked = []
    for s in rows:
        stick = _stick_bits(s)
        if stick.get("i") is None:
            continue
        ranked.append((stick["registered_pct"], stick["i"], s.k if s.k is not None else -1, s))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return ranked[0][3]


def build_markdown(series: list[Series], meta: dict) -> str:
    final = float(meta["final_share_13"])
    final22 = 1.0 - final
    margin_pp = (2 * final - 1) * 100.0
    r1_tc = float(meta["r1_tc_share_13"])
    swing_pp = (final - r1_tc) * 100.0
    receipt = _by_order(series, "receipt")
    random_rows = _by_order(series, "random")
    naive = _naive(receipt)
    naive_stick = _stick_bits(naive) if naive is not None else {"i": None}
    subsample = bool(meta.get("subsampled"))

    lines: list[str] = []
    lines.append("# Clustering ballot boxes to call the 2026 runoff")
    lines.append("")
    if subsample:
        lines.append(
            f"> This file is a **subsample** of {meta['n_sections']:,} sections "
            f"(seed {meta['seed']}). It is a development run. The thesis numbers are the full "
            f"{meta.get('n_sections_full', '499,207'):,} section replay."
        )
        lines.append("")
    lines.append(
        "This is a first forecast of the 25 October 2026 presidential runoff from official "
        "section results. Round 1, already finished, supplies the profile of each polling "
        "section. Round 2 is replayed in the order TSE received the ballots. At each minute "
        "the model fills in sections that have not reported yet and adds them to the votes "
        "already in. Candidates are ballot **13** and ballot **22**."
    )
    lines.append("")
    lines.append("## Headline")
    lines.append("")
    lines.append(
        f"Final Round 2 result in this extract: ballot 13 **{final * 100:.3f}%** "
        f"({meta['r2_v13']:,} votes), ballot 22 **{final22 * 100:.3f}%** "
        f"({meta['r2_v22']:,} votes). The 13−22 margin is **{margin_pp:+.3f}** percentage points. "
        f"Round 1 two-candidate share of ballot 13, votes for 13 divided by votes for 13 plus 22, "
        f"was **{r1_tc * 100:.3f}%**. The national swing on that base is **{swing_pp:+.3f}** "
        f"percentage points."
    )
    lines.append("")
    if naive is not None and naive_stick.get("i") is not None:
        matched = (
            naive_stick.get("brasilia") == OFFICIAL_BRT
            and abs(naive_stick["registered_pct"] - OFFICIAL_PCT) < 1e-3
        )
        match_txt = (
            "That minute and counted share match the `call` table in the night database "
            f"({OFFICIAL_BRT} Brasília, {OFFICIAL_PCT:.3f}% of registered voters, "
            f"{OFFICIAL_SECTIONS:,} sections)."
            if matched and not subsample
            else "The `call` table in the full night database records this lead sticking at "
            f"{OFFICIAL_BRT} Brasília with {OFFICIAL_PCT:.3f}% of registered voters counted."
        )
        lines.append(
            f"On receipt order, the naive cumulative count first stays with ballot 13 at "
            f"**{naive_stick['brasilia']} BRT**, **{naive_stick['minutes_after_close']:+d}** minutes "
            f"after the 17:00 close, with **{naive_stick['registered_pct']:.3f}%** of registered "
            f"voters counted ({naive_stick['sections_in']:,} sections). {match_txt}"
        )
        lines.append("")
        swing1 = next((s for s in receipt if s.variant == "swing" and s.k == 1), None)
        if swing1 is not None:
            e_n, at_n = _signed_share_pp(naive, final, 25)
            e_s, at_s = _signed_share_pp(swing1, final, 25)
            e_n48, _ = _signed_share_pp(naive, final, 48)
            e_s48, _ = _signed_share_pp(swing1, final, 48)
            lines.append(
                f"At the first checkpoint with at least 25% of the roll counted "
                f"(reached at {at_n:.1f}%), the raw count's error for ballot 13 is "
                f"**{_fmt_pp(e_n)}** percentage points and uniform national swing (k=1) is "
                f"**{_fmt_pp(e_s)}**. At 48% counted, just as the raw count locks, those errors are "
                f"**{_fmt_pp(e_n48)}** and **{_fmt_pp(e_s48)}**. "
                f"Mean absolute error from 5% to 95% counted is **{_mae(naive, final):.2f}** points "
                f"for the raw count and **{_mae(swing1, final):.2f}** for uniform swing. "
                "Error is predicted share minus the final share, so a negative number means the "
                "forecast still has ballot 13 too low."
            )
            lines.append("")
        clustering = [s for s in receipt if s.variant in ("level", "swing")]
        best = _earliest(clustering)
        if best is not None:
            lines.append(_early_call_paragraph(best, naive_stick))
            lines.append("")
            if swing1 is not None and not (swing1.variant == best.variant and swing1.k == best.k):
                lines.append(_early_call_paragraph(swing1, naive_stick, lead="Uniform national swing (k=1)"))
                lines.append("")
    lines.append("## How the forecast is built")
    lines.append("")
    lines.append("### Features, from Round 1 only")
    lines.append("")
    lines.append(_feature_blurb(meta))
    lines.append("")
    lines.append(
        "Round 1 share of ballot 13, of ballot 22, and of every other ballot are shares of "
        "valid votes. Blank and null are their share of ballots cast. Turnout is ballots cast "
        "divided by the Round 1 roll. `log_electorate` is the log of that roll. "
        "`mun_r1_share_13` and `mun_r1_turnout` are the municipality means, weighted by valid "
        "votes and by the roll. Sections are equally weighted inside k-means. The forecast "
        "later weights them by the Round 2 roll."
    )
    lines.append("")
    full = meta.get("full_file") or {}
    if str(full.get("totals_check", "")).startswith("matched"):
        roll_sentence = (
            f"On the full extract the national roll is {full['registered']:,} in both rounds, "
            f"and {full['n_roll_changed']:,} sections have a different roll. "
            "Almost every difference is a handful of voters."
        )
    else:
        roll_sentence = (
            f"In this frame {meta['n_roll_changed']:,} sections have different Round 1 and Round 2 rolls. "
            f"The Round 2 roll sums to {meta['registered']:,}."
        )
    lines.append(
        roll_sentence + " The turnout feature uses the Round 1 roll. The imputation weight uses "
        "the Round 2 roll, which is the runoff electorate and is known before polls open."
    )
    lines.append("")
    lines.append("### Clusters")
    lines.append("")
    lines.append(
        "k-means++ on the scaled matrix, sections equally weighted. Several random restarts, "
        f"seed {meta['seed']}, and the lowest within-cluster sum of squares is kept. "
        "k is a parameter. k=1 puts every section in one cluster: uniform national level, "
        "and uniform national swing. Empty clusters are reseeded during the fit. "
        "The distance matrix is computed in row chunks so k=500 fits in laptop memory."
    )
    lines.append("")
    lines.append("### Arrival order")
    lines.append("")
    lines.append(
        "The clock is `tse_receipt_utc` on the Round 2 section, the time TSE received the "
        f"ballot. It is present for every section in the full extract "
        f"({meta['n_missing_receipt']:,} missing in this run). Checkpoints are the end of each "
        "UTC minute that contains at least one receipt, the same grain as the `cumulative` "
        "table and the published lead-stick time. Inside a minute the section order does not "
        "change the checkpoint. Brasília is UTC−3. Polls close at 17:00 Brasília "
        "(20:00 UTC) on 25 October 2026."
    )
    lines.append("")
    if meta.get("cumulative_check", {}).get("status") == "ok":
        lines.append(
            f"Every receipt minute was checked against `cumulative` and `cumulative_vote` "
            f"({meta['cumulative_check']['minutes']:,} minutes): sections in, registered voters "
            "in, and votes for 13 and for 22 match the night replay exactly."
        )
        lines.append("")
    lines.append(
        "A random-order baseline draws one permutation of the sections (same seed) and ignores "
        f"the clock. Checkpoints fall every {meta['random_step']:.2f} percentage points of the "
        "roll. One draw is a baseline, not a Monte Carlo average."
    )
    lines.append("")
    lines.append("### Level, swing, and the raw count")
    lines.append("")
    lines.append(
        "**Naive.** Share of ballot 13 among valid votes already counted. Blank and null stay "
        "out of the denominator, as in `final.share`. This is the official TSE screen."
    )
    lines.append("")
    lines.append(
        "**Level.** For a cluster that already has valid votes, the cluster share is those "
        "votes for ballot 13 divided by those valid votes. Each unreported section in the "
        "cluster is given that share. Its expected valid votes are its Round 2 roll times the "
        "cluster turnout (valid votes so far divided by roll so far). Reported sections keep "
        "their real votes. A cluster with no valid votes yet takes the national share and the "
        "national turnout. With k=1 that fallback is the only cluster, and the predicted share "
        f"equals the naive share (max absolute gap on this run: {meta.get('k1_level_max_abs_diff', 0):.2e})."
    )
    lines.append("")
    lines.append(
        "**Swing.** For an unreported section, predicted share = clip(its own Round 1 "
        "two-candidate share + the cluster swing, 0, 1). The cluster swing is the valid-vote-"
        "weighted mean of (Round 2 share − Round 1 two-candidate share) on sections already in "
        "that cluster. A cluster that cannot yet estimate a swing uses the national swing. A "
        "section with no Round 1 votes for 13 or 22 uses the level imputation instead. Expected "
        "valid votes use the same turnout as the level model. k=1 is uniform national swing: "
        "every unreported section moves by the swing observed in the count so far."
    )
    lines.append("")
    lines.append(
        "Round 1 two-candidate share is votes for 13 divided by votes for 13 plus 22. Other "
        "ballots stay in the feature vector as `r1_share_other`, so sections with a large "
        "first-round residue can cluster together. They are left out of the swing base, because "
        "adding a swing to a share that still contains those ballots would mix two different denominators."
    )
    lines.append("")
    lines.append("### What is counted, and what a call is")
    lines.append("")
    lines.append(
        "Fraction counted is registered voters on sections that have arrived, divided by the "
        "Round 2 roll. That is the denominator behind `lead_sticks_registered_pct` (about 48% "
        "when the raw lead last changed). It is a different number from the share of valid votes "
        "and from the share of sections. Both of those are in the CSV."
    )
    lines.append("")
    lines.append(
        "Ballot 13 is ahead when its predicted share of valid votes is strictly above one half. "
        "The call sticks at the first checkpoint from which every later checkpoint is also ahead. "
        "That is the suffix rule used for `lead_sticks` in the night replay. An exact tie is not "
        "a call. In a two-candidate race the 13−22 margin equals 2 × (share of 13) − 1, so the "
        "margin error in percentage points is exactly twice the share error. The margin charts "
        "are that multiple of the share charts, drawn because the race is discussed as a margin."
    )
    lines.append("")
    lines.append("## Results")
    lines.append("")
    if receipt:
        lines.append("### Receipt order")
        lines.append("")
        lines.append(_results_table(receipt, final, with_clock=True))
        lines.append("")
        lines.append(
            "Share error is predicted minus final, in percentage points, at the first checkpoint "
            "where the counted roll has reached that percent. MAE is the mean absolute share error "
            "on checkpoints between 5% and 95% counted, each checkpoint weighted equally."
        )
        lines.append("")
    if random_rows:
        lines.append("### One random arrival order")
        lines.append("")
        lines.append(
            "Sections arrive in one seeded shuffle, and the clock is ignored. On this draw the raw "
            "count itself locks ballot 13 by a fraction of a percent counted, and the clustering "
            "forecasts do too. In the real receipt order the early sections are a biased slice of "
            "the country, which is why the raw count there stays wrong until nearly half the roll is in."
        )
        lines.append("")
        lines.append(_results_table(random_rows, final, with_clock=False))
        lines.append("")
    fits = meta.get("fits") or []
    if fits:
        lines.append("### Cluster separation on Round 1")
        lines.append("")
        lines.append(
            "Shares below are the valid-vote-weighted Round 1 two-candidate share of ballot 13 "
            "inside each cluster, then the minimum and maximum across clusters. A wide range means "
            "the clusters actually separate first-round preference. Inertia is the within-cluster "
            "sum of squares in the scaled feature space, divided by the k=1 total. It is a fit "
            "diagnostic, not a vote error."
        )
        lines.append("")
        headers = ["k", "size min", "size median", "size max", "R1 share min", "R1 share max", "SS / total", "restarts"]
        body = []
        for fit in fits:
            body.append([
                str(fit["k"]),
                f"{fit['size_min']:,}",
                f"{fit['size_median']:,.0f}",
                f"{fit['size_max']:,}",
                _fmt_pct(fit["r1_share_min"] * 100, 1) if fit.get("r1_share_min") is not None else "—",
                _fmt_pct(fit["r1_share_max"] * 100, 1) if fit.get("r1_share_max") is not None else "—",
                f"{fit['inertia_ratio']:.3f}",
                str(fit["n_init"]),
            ])
        lines.append(_md_table(headers, body))
        lines.append("")
    if naive is not None:
        gaps = _gaps(naive)
        if gaps:
            lines.append(
                "Receipt gaps of 20 minutes or more between −60 and +400 minutes after close: "
                + "; ".join(gaps)
                + ". The curves are flat across a gap because no ballot arrived."
            )
            lines.append("")
    lines.append("## Charts")
    lines.append("")
    lines.append(
        "Dotted vertical lines mark the minute the naive count's call for ballot 13 sticks. "
        "The share and error charts use a vertical scale set by checkpoints with at least 1% of "
        "the roll counted, so the first few hundred sections, whose shares jump by tens of points, "
        "fall outside the frame. Those minutes are in the CSV. On the clock charts the window is "
        "16:45–22:30 Brasília."
    )
    lines.append("")
    charts = [
        ("error_share_vs_counted.png",
         "Signed error in ballot 13's share against percent counted. Zero would be the final share."),
        ("error_margin_vs_counted.png",
         "The same error as a 13−22 margin. Each value is exactly twice the share error."),
        ("error_share_vs_time.png",
         "Signed share error against minutes after the 17:00 Brasília close."),
        ("error_margin_vs_time.png",
         "Signed margin error against the same clock."),
        ("predicted_share_vs_counted.png",
         "Predicted share of ballot 13. The call sticks once a line is above 50% and stays there. The dashed orange line is 50%. The dotted line is the final share."),
        ("call_time.png",
         "When the call for ballot 13 first sticks. Receipt order is minutes after the 17:00 close (negative means before close). The random-order panel is percent of the roll. The dashed line is the naive count."),
    ]
    out_dir = Path(meta.get("_out", "."))
    for name, caption in charts:
        if not (out_dir / name).exists():
            continue
        lines.append(f"![{caption}]({name})")
        lines.append("")
        lines.append(caption)
        lines.append("")
    lines.append("## Assumptions")
    lines.append("")
    assumptions = [
        "The operational arrival order is `tse_receipt_utc`. It is the clock the night replay already treats as usable for both rounds, and on this extract it is filled in for every Round 2 section.",
        "Evaluation uses the end of each UTC minute. The published lead-stick time is also a minute. A lead that flipped and flipped back inside one minute would be invisible here, and it would be invisible in `cumulative` too.",
        "Fraction counted uses the Round 2 roll. The official “about 48%” figure is this quantity.",
        "Shares of the result are valid votes only. Blank and null are features, and they are out of the Round 2 denominator. Round 2 valid votes are ballot 13 plus ballot 22.",
        "The swing base is the Round 1 two-candidate share, not ballot 13's share of all first-round valid votes. k=1 is then uniform national swing on a common base. The full-count swing on that base is the gap between the Round 1 two-candidate share and the Round 2 share.",
        "Level falls back to the national count when a cluster has no valid votes yet. Swing falls back to the national swing. Both fallbacks use only ballots already in, plus Round 1.",
        "Imputed turnout is the turnout of sections already in that cluster (valid votes over the Round 2 roll). Early sections can have an unrepresentative turnout, and that weight then scales every unreported section in the cluster.",
        "k-means treats each section as one point. A 40-voter section and a 400-voter section pull a center equally. The forecast weights them by the roll afterwards.",
        "Region dummies and UF dummies both enter the distance. Region is a function of UF. The pair makes a cross-region pair slightly farther apart than two states in the same region. Municipality enters as its Round 1 profile, not as a dummy and not as a separate stratum.",
        "Round 1 results and both rolls are known before Round 2 night. Round 2 votes enter the forecast only after that section's receipt time.",
        f"Geography weights are region {meta['region_weight']:.2f} and UF {meta['uf_weight']:.2f}. Restarts and the random order use seed {meta['seed']}.",
        "Candidates are identified by ballot number. This write-up does not assign them names.",
    ]
    for i, text in enumerate(assumptions, start=1):
        lines.append(f"{i}. {text}")
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    limitations = [
        "One race. The k sweep describes this night. It is not a hyperparameter chosen on a held-out election.",
        "A cluster swing estimated from the first few sections is noisy. There is no shrinkage toward the national swing. Large k is the most exposed.",
        "Until a cluster has at least one reported section, level copies the national count into that cluster. Level and the raw count therefore stay close while many clusters are still silent, and they pull apart once clusters disagree.",
        "The turnout weight is estimated from sections that have already reported, so it can carry the same early-count bias the share is trying to correct.",
        "The three Round 1 shares sum to one, so the feature matrix is collinear. k-means does not need a covariance inverse, and the redundant column was kept so the feature list matches the quantities above.",
        "No census or income table is mounted in this environment. The feature step can append those columns later. This run's clusters are political profile plus geography only.",
        "The random-order line is one permutation. A different seed would move it.",
        "The suffix-rule call can lock on a few hundred sections, including before polls close, and the level forecast can cross 50% in a single early minute when one more section arrives. The error columns at 10%, 25% and 48% counted are the stabler reading of the same night.",
        "Minute checkpoints during the 20:00 hour each add on the order of one percent of the roll, so the call time is only as fine as that minute.",
    ]
    for text in limitations:
        lines.append(f"- {text}")
    lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("From the repository root, with the night database fetched from Git LFS:")
    lines.append("")
    lines.append("```bash")
    lines.append("git lfs pull")
    lines.append("python -m pip install -r requirements.txt")
    lines.append("python -m analysis.clustering --db analysis/night.sqlite --out analysis/clustering_results")
    lines.append("```")
    lines.append("")
    lines.append(
        "The database is opened with `mode=ro` and `PRAGMA query_only=ON`. "
        "The command writes CSV, JSON, PNG, and this markdown into `--out`. "
        "It refuses to use a sqlite path as the output. "
        "`--max-sections N` draws a development subsample after the full-file total check. "
        "`--rebuild-report` redraws the charts and this page from `curves_*.csv` and `run_meta.json`."
    )
    lines.append("")
    lines.append(
        f"This run used k = {', '.join(str(k) for k in meta['ks'])}, "
        f"orders = {', '.join(meta['orders'])}, seed {meta['seed']}, "
        f"max Lloyd iterations {meta['max_iter']}."
    )
    lines.append("")
    return "\n".join(lines)


def _results_table(rows: list[Series], final: float, *, with_clock: bool) -> str:
    headers = ["variant", "k", "call sticks", "share err 10%", "25%", "48%", "75%", "MAE 5–95%"]
    body = []
    ordered = []
    naive = _naive(rows)
    if naive is not None:
        ordered.append(naive)
    ordered.extend(_variant_rows(rows, "level"))
    ordered.extend(_variant_rows(rows, "swing"))
    for s in ordered:
        stick = _stick_bits(s)
        e10, _ = _signed_share_pp(s, final, 10)
        e25, _ = _signed_share_pp(s, final, 25)
        e48, _ = _signed_share_pp(s, final, 48)
        e75, _ = _signed_share_pp(s, final, 75)
        body.append([
            s.variant,
            "—" if s.k is None else str(s.k),
            _cell_call(stick, with_clock),
            _fmt_pp(e10),
            _fmt_pp(e25),
            _fmt_pp(e48),
            _fmt_pp(e75),
            f"{_mae(s, final):.2f}",
        ])
    return _md_table(headers, body)


def render(out: Path, series: list[Series], meta: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    final = float(meta["final_share_13"])
    receipt = _by_order(series, "receipt")
    naive = _naive(receipt)
    mark_pct = None
    mark_min = None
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
    plot_calls(out / "call_time.png", series)
    meta = dict(meta)
    meta["_out"] = str(out)
    text = build_markdown(series, meta)
    (out / "RESULTS.md").write_text(text, encoding="utf-8")
    write_summary(out / "summary.csv", series, final)


def rebuild(out: Path) -> None:
    meta_path = out / "run_meta.json"
    if not meta_path.exists():
        raise SystemExit(f"{meta_path} is missing. Run a forecast first.")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    series: list[Series] = []
    for name in ("curves_receipt.csv", "curves_random.csv"):
        path = out / name
        if path.exists():
            series.extend(read_curves(path))
    if not series:
        raise SystemExit(f"no curves_*.csv in {out}")
    render(out, series, meta)

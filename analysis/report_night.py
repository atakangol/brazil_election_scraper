"""Print the headline numbers from analysis/night.sqlite.

    python -m analysis.report_night
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from analysis.build_night import DEFAULT_OUT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    conn = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)

    print("Coverage")
    for row in conn.execute(
        """
        SELECT round, COUNT(*), SUM(has_votes = 0), SUM(registered), SUM(valid),
               SUM(blank), SUM(null_votes), SUM(copies > 1), SUM(role = 'sample')
        FROM section GROUP BY round
        """
    ):
        rnd, n, no_votes, reg, valid, blank, null, dup, sample = row
        print(
            f"  round {rnd}: {n:,} sections, {no_votes:,} without votes, "
            f"{reg:,} registered, {valid:,} valid, {blank:,} blank, {null:,} null, "
            f"{dup:,} held by more than one machine, {sample:,} first saved as a sample"
        )

    print("\nClock spans (UTC)")
    for col in ("tse_receipt_utc", "tse_avail_utc", "local_discovery_utc", "local_download_utc"):
        for rnd, lo, hi in conn.execute(
            f"SELECT round, MIN({col}), MAX({col}) FROM section GROUP BY round"
        ):
            print(f"  round {rnd} {col:20} {lo} .. {hi}")

    print("\nFinal standings")
    for rnd, rank, cand, votes, share in conn.execute(
        "SELECT round, rank, candidate, votes, share FROM final WHERE rank <= 5 ORDER BY round, rank"
    ):
        print(f"  round {rnd} #{rank} candidate {cand:>4}: {votes:>12,} ({share:.3%})")

    print("\nCalls (Brasília time, minutes after 17:00 close, % of registered voters in)")
    for r in conn.execute(
        """
        SELECT round, clock, question, answer,
               lead_sticks_brasilia, lead_sticks_after_close_min, lead_sticks_registered_pct,
               lock_brasilia, lock_after_close_min, lock_registered_pct, note
        FROM call ORDER BY round, question, clock
        """
    ):
        (rnd, clock, question, answer, ls, ls_min, ls_pct, lk, lk_min, lk_pct, note) = r
        if answer is None and ls is None and lk is None:
            print(f"  round {rnd} {clock:8} {question:8} -- {note}")
            continue

        def fmt(when, minutes, pct):
            if when is None:
                return "never"
            return f"{when} ({minutes:+d} min, {pct:.1f}% in)"

        print(
            f"  round {rnd} {clock:8} {question:8} answer={answer}\n"
            f"      lead sticks: {fmt(ls, ls_min, ls_pct)}\n"
            f"      locked:      {fmt(lk, lk_min, lk_pct)}"
        )
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

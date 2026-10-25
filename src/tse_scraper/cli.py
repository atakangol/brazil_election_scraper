"""CLI entrypoints: run / status."""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import sys
from pathlib import Path

from tse_scraper import __version__
from tse_scraper.app import run_collector
from tse_scraper.config import Settings, parse_uf_list
from tse_scraper.db import Database


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tse-scraper",
        description="TSE section-level presidential BU collector (Brazil 2026)",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Start continuous EA16→EA18→BU collector")
    run.add_argument(
        "--round",
        type=int,
        choices=(1, 2),
        default=2,
        help="Election round (default: 2 = 6258/3221)",
    )
    run.add_argument("--pleito", type=int, default=None, help="Override pleito code")
    run.add_argument("--election", type=int, default=None, help="Override election code")
    run.add_argument("--cycle", type=str, default=None, help="Override cycle (ele2026)")
    run.add_argument("--max-rps", type=float, default=60.0, help="Target requests/sec")
    run.add_argument(
        "--ea16-interval",
        type=float,
        default=60.0,
        help="Seconds between EA16 full polls",
    )
    run.add_argument("--workers", type=int, default=32, help="Download worker count")
    run.add_argument(
        "--uf",
        type=str,
        default=None,
        help="Comma-separated UF filter (e.: AC,SP,ZZ)",
    )
    run.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help=(
            "Directory for SQLite + raw archives. "
            "If omitted you will be asked (default: data_r<round>)"
        ),
    )
    run.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Do not prompt; accept default data dir",
    )
    run.add_argument(
        "--no-ele-c",
        action="store_true",
        help="Skip refreshing codes from ele-c.json",
    )
    run.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Debug logging",
    )

    status = sub.add_parser("status", help="Show SQLite archive counters")
    status.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Data directory containing archive.sqlite3 (default: data_r<round>)",
    )
    status.add_argument(
        "--round",
        type=int,
        choices=(1, 2),
        default=2,
        help="Round whose default data dir to inspect",
    )
    return p


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logging.getLogger("aiosqlite").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "status":
        data_dir = args.data_dir or Path(f"data_r{args.round}")
        return asyncio.run(_cmd_status(data_dir))

    if args.command == "run":
        _setup_logging(args.verbose)
        try:
            ufs = parse_uf_list(args.uf)
        except ValueError as exc:
            parser.error(str(exc))
        data_dir = _choose_data_dir(args.data_dir, args.round, assume_yes=args.yes)
        if data_dir is None:
            return 1
        settings = Settings.for_round(
            args.round,
            max_rps=args.max_rps,
            ea16_interval_s=args.ea16_interval,
            workers=args.workers,
            ufs=ufs,
            data_dir=data_dir,
            pleito=args.pleito,
            election=args.election,
            cycle=args.cycle,
        )
        try:
            asyncio.run(
                run_collector(settings, refresh_ele_c=not args.no_ele_c)
            )
        except KeyboardInterrupt:
            logging.getLogger(__name__).info("Interrupted")
            return 130
        return 0

    parser.error(f"Unknown command {args.command}")
    return 2


MIN_FREE_GB = 100


def _free_gb(path: Path) -> float | None:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free / 1024**3
    except OSError:
        return None


def _clean_path_input(raw: str) -> str:
    """Strip quotes and stray prompt characters users often paste (e.g. trailing '>')."""
    s = raw.strip().strip('"').strip("'").strip()
    # Remove trailing shell-prompt leftovers like ">" or ">>"
    while s and s[-1] in "<>|":
        s = s[:-1].rstrip()
    return s


def _try_prepare_dir(path: Path) -> str | None:
    """Create the directory; return an error message if it is unusable."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_bytes(b"")
        probe.unlink()
        return None
    except OSError as exc:
        return str(exc)


def _choose_data_dir(
    given: Path | None, round_num: int, *, assume_yes: bool
) -> Path | None:
    """Return a usable data dir, prompting interactively when not provided."""
    default = Path(f"data_r{round_num}")
    interactive = given is None and not assume_yes and sys.stdin.isatty()

    if interactive:
        print("Where should the archive be stored? (SQLite + raw BU/EA18 files)")
        print(f"Expected size: 10-40 GB per round; {MIN_FREE_GB} GB free recommended.")

    while True:
        if given is not None:
            chosen = given
        elif not interactive:
            chosen = default
        else:
            raw = _clean_path_input(input(f"Data directory [{default}]: "))
            chosen = Path(raw) if raw else default

        chosen = chosen.expanduser()
        err = _try_prepare_dir(chosen)
        if err:
            print(f"Cannot use '{chosen}': {err}")
            if not interactive:
                return None
            given = None
            continue

        free = _free_gb(chosen)
        if free is not None:
            print(f"Using {chosen.resolve()}  (free space: {free:.0f} GB)")
            if free < MIN_FREE_GB and interactive:
                ans = input(
                    f"Less than {MIN_FREE_GB} GB free. Continue anyway? [y/N]: "
                ).strip().lower()
                if ans not in ("y", "yes"):
                    given = None
                    continue
        else:
            print(f"Using {chosen}")
        return chosen


async def _cmd_status(data_dir: Path) -> int:
    db_path = data_dir / "archive.sqlite3"
    if not db_path.is_file():
        print(f"No database at {db_path}")
        return 1
    db = Database(db_path)
    await db.connect()
    try:
        counts = await db.status_counts()
        cfg = await db.get_meta("run_config")
        print(f"database: {db_path}")
        if cfg:
            print(f"config:   {cfg}")
        for k, v in counts.items():
            print(f"{k}: {v}")
    finally:
        await db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

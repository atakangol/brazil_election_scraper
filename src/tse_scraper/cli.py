"""CLI entrypoints: run / status."""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import socket
import sys
from pathlib import Path

from tse_scraper import __version__
from tse_scraper.app import StartupError, run_collector
from tse_scraper.config import Settings, parse_uf_list
from tse_scraper.db import Database
from tse_scraper.merge import merge_databases, resolve_db_inputs
from tse_scraper.sharding import parse_shard_spec, shard_label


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
    run.add_argument(
        "--rate",
        "--max-rps",
        dest="max_rps",
        type=float,
        default=60.0,
        help="Starting/target requests/sec for this node (adaptive; hard cap 98)",
    )
    run.add_argument(
        "--shard",
        type=str,
        default="0/1",
        help="Shards owned by this node, e.g. 1/3 or 0,2/3 (default 0/1 = everything)",
    )
    run.add_argument(
        "--node-id",
        type=str,
        default=None,
        help="Node identifier stored on rows and status file (default: hostname)",
    )
    run.add_argument(
        "--seed-from",
        nargs="+",
        default=None,
        metavar="SQLITE",
        help="Other node DB(s) (file or data dir) to import done hashes from for owned shards",
    )
    run.add_argument(
        "--force",
        action="store_true",
        help="Run even if shard/node flags differ from those stored in the DB",
    )
    run.add_argument(
        "--no-throttle-403",
        action="store_true",
        help="Treat HTTP 403 as a plain miss instead of a rate-limit signal",
    )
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
            "If omitted you will be asked (default: data_r<round>, or "
            "data_r<round>_shard<ids>of<N> when --shard N > 1)"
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

    merge = sub.add_parser(
        "merge", help="Merge node databases into one deduplicated SQLite file"
    )
    merge.add_argument("out", type=Path, help="Output SQLite path (must not exist)")
    merge.add_argument(
        "inputs",
        nargs="+",
        help="Input DB files or data dirs (globs are expanded, also on PowerShell)",
    )
    return p


class _ConsoleFormatter(logging.Formatter):
    """Plain time + message. Level and traceback only when something is wrong."""

    def format(self, record: logging.LogRecord) -> str:
        stamp = self.formatTime(record, "%H:%M:%S")
        message = record.getMessage()
        if record.levelno >= logging.WARNING:
            line = f"{stamp} {record.levelname} {message}"
        else:
            line = f"{stamp} {message}"
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            line = f"{line}\n{record.exc_text}"
        if record.stack_info:
            line = f"{line}\n{self.formatStack(record.stack_info)}"
        return line


def _setup_logging(verbose: bool) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_ConsoleFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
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

    if args.command == "merge":
        try:
            inputs = resolve_db_inputs(args.inputs)
            merge_databases(args.out, inputs)
        except (FileNotFoundError, FileExistsError, ValueError) as exc:
            print(f"merge failed: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "run":
        _setup_logging(args.verbose)
        try:
            ufs = parse_uf_list(args.uf)
            shard_ids, n_shards = parse_shard_spec(args.shard)
            seed_paths = resolve_db_inputs(args.seed_from) if args.seed_from else []
        except (ValueError, FileNotFoundError) as exc:
            parser.error(str(exc))
        node_id = (args.node_id or socket.gethostname() or "node").strip()
        if n_shards == 1:
            default_dir = Path(f"data_r{args.round}")
        else:
            default_dir = Path(f"data_r{args.round}_shard{shard_label(shard_ids, n_shards)}")
        data_dir = _choose_data_dir(
            args.data_dir, default_dir, assume_yes=args.yes
        )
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
            shard_ids=shard_ids,
            n_shards=n_shards,
            node_id=node_id,
            throttle_on_403=not args.no_throttle_403,
        )
        try:
            asyncio.run(
                run_collector(
                    settings,
                    refresh_ele_c=not args.no_ele_c,
                    seed_from=seed_paths,
                    force=args.force,
                )
            )
        except StartupError as exc:
            logging.getLogger(__name__).error("%s", exc)
            return 2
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
    given: Path | None, default: Path, *, assume_yes: bool
) -> Path | None:
    """Return a usable data dir, prompting interactively when not provided."""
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
        n_shards = await db.get_meta("n_shards")
        if n_shards:
            print(
                f"shards:   {await db.get_meta('shard_ids')}/{n_shards} "
                f"node={await db.get_meta('node_id')}"
            )
        for k, v in counts.items():
            print(f"{k}: {v}")
    finally:
        await db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Download enrichment files into an isolated folder.

Completed files are left in place. A new download is written to ``*.part`` and
renamed onto the destination only after the byte count checks out. A later run
continues a ``*.part`` file when the server honours HTTP Range.

``analysis/night.sqlite`` and the Round 1 / Round 2 archive folders are refused
as destinations. The command does not open those files.

Run from the repository root::

    python -m analysis.enrichment --list
    python -m analysis.enrichment --dry-run --tier 1 --dest "E:\\Brazilelection data\\enrichment"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from analysis.enrichment.catalog import (
    DatasetInfo,
    RemoteFile,
    datasets,
    select_files,
)

EXAMPLE_DEST = r"E:\Brazilelection data\enrichment"
USER_AGENT = "brazil-election-enrichment/0.1 (research downloader)"
MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
CHUNK = 1024 * 1024
DEFAULT_ATTEMPTS = 5
DEFAULT_JOBS = 2
DEFAULT_INTERVAL_S = 0.25
DEFAULT_READ_TIMEOUT_S = 120.0
BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 30.0
MAX_RETRY_AFTER_S = 120.0
RETRY_STATUSES = frozenset({403, 408, 425, 429, 500, 502, 503, 504})

# Folders and file names that belong to the election archives. A destination
# is refused when one of these appears outside an ``enrichment`` directory.
_PROTECTED_DIRS = frozenset({
    "raw",
    "logs",
    "brazil_results",
    "data_r2_shard2of3",
    "data_r2_shard0of6",
    "status",
})
_ARCHIVE_FILES = frozenset({
    "archive.sqlite3",
    "archive.sqlite3-wal",
    "archive.sqlite3-shm",
    "night.sqlite",
    "data_r2_shard0of6.zip",
})
_ARCHIVE_ROOT_NAMES = frozenset({"brazilelection data"})
_CONTENT_RANGE_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)
_DATED_ARCHIVE_RE = re.compile(r"r[12]_\d{8}\Z")

Sleeper = Callable[[float], None]


class EnrichmentError(Exception):
    """Base error for the enrichment downloader."""


class DestRefused(EnrichmentError):
    """The destination would write into an election archive or the checkout."""


class RetryableError(EnrichmentError):
    """A transfer failed in a way the next attempt can continue."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class FatalDownloadError(EnrichmentError):
    """A transfer failed and retrying it will not help."""


@dataclass(frozen=True, slots=True)
class FetchMeta:
    sha256: str
    nbytes: int
    etag: str | None
    last_modified: str | None
    resumed: bool


@dataclass(frozen=True, slots=True)
class Outcome:
    file_id: str
    action: str
    detail: str = ""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def configure_stdio() -> None:
    """Ask the console for UTF-8 so Windows cp1252 does not crash on paths."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def part_path(final: Path) -> Path:
    return final.with_name(final.name + ".part")


def incoming_path(final: Path) -> Path:
    return final.with_name(final.name + ".part.incoming")


def local_path(root: Path, spec: RemoteFile) -> Path:
    relative = Path(spec.relpath)
    if relative.is_absolute() or ".." in relative.parts:
        raise EnrichmentError(f"Unsafe relative path: {spec.relpath}")
    return root.joinpath(*relative.parts)


def _blocked_component(name: str) -> bool:
    low = name.lower()
    if low in _PROTECTED_DIRS or low in _ARCHIVE_FILES:
        return True
    if low.startswith("data_r1") or low.startswith("data_r2"):
        return True
    if _DATED_ARCHIVE_RE.fullmatch(low):
        return True
    return False


def check_dest(dest: Path) -> Path:
    """Resolve ``dest`` or refuse it.

    Allowed examples: ``E:\\Brazilelection data\\enrichment`` and any folder
    that is outside the git checkout and outside the archive directories.
    The archive root itself is refused, so files cannot land beside
    ``archive.sqlite3``.
    """
    resolved = dest.expanduser().resolve(strict=False)
    try:
        resolved.relative_to(repo_root())
    except ValueError:
        inside_repo = False
    else:
        inside_repo = True
    if inside_repo:
        raise DestRefused(
            f"Refusing to download into the repository ({resolved}). "
            f"Pass a folder outside the checkout, for example {EXAMPLE_DEST}"
        )
    if resolved.exists() and not resolved.is_dir():
        raise DestRefused(f"{resolved} is a file. Pass a directory.")
    parts = [part.lower() for part in resolved.parts]
    if parts and parts[-1] in _ARCHIVE_FILES:
        raise DestRefused(
            f"Refusing {resolved}. That name belongs to the election archive. "
            f"Use a folder such as {EXAMPLE_DEST}"
        )
    if "enrichment" in parts:
        prefix = parts[: parts.index("enrichment")]
    else:
        prefix = parts
        if parts and parts[-1] in _ARCHIVE_ROOT_NAMES:
            raise DestRefused(
                f"Refusing the archive root {resolved}. "
                f"Downloads belong in {EXAMPLE_DEST}"
            )
        if len(parts) >= 2 and parts[-2] in _ARCHIVE_ROOT_NAMES:
            raise DestRefused(
                f"Refusing {resolved}, beside the election archive. "
                f"Use {EXAMPLE_DEST}"
            )
    for part in prefix:
        if _blocked_component(part):
            raise DestRefused(
                f"Refusing {resolved} because '{part}' is an election-archive folder. "
                f"Use {EXAMPLE_DEST}"
            )
    if (resolved / "archive.sqlite3").exists():
        raise DestRefused(
            f"Refusing {resolved} because it already holds archive.sqlite3. "
            f"Use {EXAMPLE_DEST}"
        )
    return resolved


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


def backoff_seconds(attempt: int, rng: random.Random, retry_after: float | None) -> float:
    if retry_after is not None and retry_after > 0:
        return min(retry_after, MAX_RETRY_AFTER_S)
    return rng.uniform(0.0, min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2**attempt))


def _int_header(value: str | None) -> int | None:
    if value is None or not value.strip().isdigit():
        return None
    return int(value.strip())


def _parse_content_range(value: str | None) -> tuple[int | None, int | None]:
    if not value:
        return None, None
    match = _CONTENT_RANGE_RE.search(value)
    if match is None:
        return None, None
    start = int(match.group(1))
    total = None if match.group(3) == "*" else int(match.group(3))
    return start, total


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _discard_temp(path: Path) -> None:
    if path.name.endswith(".part") or path.name.endswith(".part.incoming"):
        path.unlink(missing_ok=True)


def _write_chunks(handle, response: httpx.Response, digest: hashlib._Hash) -> None:
    for chunk in response.iter_bytes(CHUNK):
        if not chunk:
            continue
        handle.write(chunk)
        digest.update(chunk)
    handle.flush()
    os.fsync(handle.fileno())


def _write_full(
    response: httpx.Response,
    part: Path,
    incoming: Path,
    etag: str | None,
    last_modified: str | None,
    total: int | None,
) -> FetchMeta:
    """Write a full 200 body to ``*.part.incoming``, then move it onto ``*.part``."""
    digest = hashlib.sha256()
    incoming.parent.mkdir(parents=True, exist_ok=True)
    with incoming.open("wb") as handle:
        _write_chunks(handle, response, digest)
    nbytes = incoming.stat().st_size
    if total is not None and nbytes != total:
        _discard_temp(incoming)
        raise RetryableError(f"incomplete file ({nbytes} of {total} bytes)")
    os.replace(incoming, part)
    return FetchMeta(digest.hexdigest(), nbytes, etag, last_modified, resumed=False)


def _head_length(client: httpx.Client, url: str) -> int | None:
    try:
        response = client.head(url)
    except httpx.HTTPError as exc:
        raise RetryableError(f"HEAD failed: {exc}") from exc
    if response.status_code != 200:
        return None
    return _int_header(response.headers.get("Content-Length"))


def _append_range(
    response: httpx.Response,
    part: Path,
    incoming: Path,
    existing: int,
    etag: str | None,
    last_modified: str | None,
    content_range: str | None,
    content_length: str | None,
) -> FetchMeta:
    start, total = _parse_content_range(content_range)
    if start is None:
        raise RetryableError("HTTP 206 without a Content-Range")
    if start == 0 and existing > 0:
        slice_length = _int_header(content_length)
        return _write_full(response, part, incoming, etag, last_modified, slice_length or total)
    if start != existing:
        raise RetryableError(f"range starts at {start}, local partial is {existing} bytes")
    digest = hashlib.sha256()
    if existing:
        with part.open("rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                digest.update(chunk)
    with part.open("ab") as handle:
        _write_chunks(handle, response, digest)
    nbytes = part.stat().st_size
    if total is not None and nbytes != total:
        raise RetryableError(f"incomplete file ({nbytes} of {total} bytes)")
    slice_length = _int_header(content_length)
    if total is None and slice_length is not None and nbytes != existing + slice_length:
        raise RetryableError(f"incomplete range ({nbytes - existing} of {slice_length} bytes)")
    return FetchMeta(digest.hexdigest(), nbytes, etag, last_modified, resumed=existing > 0)


def _one_request(client: httpx.Client, url: str, part: Path, incoming: Path) -> FetchMeta:
    existing = part.stat().st_size if part.is_file() else 0
    headers: dict[str, str] = {}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    saw_416 = False
    etag: str | None = None
    last_modified: str | None = None
    try:
        with client.stream("GET", url, headers=headers) as response:
            status = response.status_code
            etag = response.headers.get("ETag")
            last_modified = response.headers.get("Last-Modified")
            if status in RETRY_STATUSES:
                raise RetryableError(
                    f"HTTP {status}",
                    retry_after=parse_retry_after(response.headers.get("Retry-After")),
                )
            if status == 200:
                total = _int_header(response.headers.get("Content-Length"))
                return _write_full(response, part, incoming, etag, last_modified, total)
            if status == 206:
                return _append_range(
                    response,
                    part,
                    incoming,
                    existing,
                    etag,
                    last_modified,
                    response.headers.get("Content-Range"),
                    response.headers.get("Content-Length"),
                )
            if status != 416:
                raise FatalDownloadError(f"HTTP {status} for {url}")
            saw_416 = True
    except httpx.TimeoutException as exc:
        raise RetryableError(f"timeout: {exc}") from exc
    except httpx.TransportError as exc:
        raise RetryableError(f"connection error: {exc}") from exc
    if not saw_416:
        raise FatalDownloadError(f"no response for {url}")
    total = _head_length(client, url)
    if total is not None and existing == total and existing > 0:
        return FetchMeta(_hash_file(part), existing, etag, last_modified, resumed=True)
    _discard_temp(part)
    raise RetryableError("server rejected the byte range")


def transfer(
    client: httpx.Client,
    url: str,
    final: Path,
    *,
    attempts: int,
    sleeper: Sleeper,
    rng: random.Random,
) -> FetchMeta:
    """Download ``url`` to ``final`` via a ``*.part`` file. Rename is atomic."""
    final.parent.mkdir(parents=True, exist_ok=True)
    part = part_path(final)
    incoming = incoming_path(final)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            meta = _one_request(client, url, part, incoming)
        except RetryableError as exc:
            last_error = exc
            if attempt + 1 >= attempts:
                break
            sleeper(backoff_seconds(attempt, rng, exc.retry_after))
            continue
        os.replace(part, final)
        _discard_temp(incoming)
        return meta
    message = str(last_error) if last_error else "download failed"
    raise FatalDownloadError(f"{url}: {message}")


class Manifest:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / MANIFEST_NAME
        self._lock = threading.Lock()
        self.data = self._load()

    def _load(self) -> dict:
        if not self.path.is_file():
            return {"version": MANIFEST_VERSION, "files": {}}
        loaded = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise EnrichmentError(f"{self.path} is not a JSON object")
        files = loaded.get("files")
        if not isinstance(files, dict):
            loaded["files"] = {}
        loaded["version"] = MANIFEST_VERSION
        return loaded

    def get(self, file_id: str) -> dict | None:
        with self._lock:
            entry = self.data["files"].get(file_id)
            return dict(entry) if isinstance(entry, dict) else None

    def update(self, file_id: str, entry: dict) -> None:
        with self._lock:
            self.data["version"] = MANIFEST_VERSION
            self.data["updated_at"] = utc_now_iso()
            self.data["files"][file_id] = entry
            self._save_locked()

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        text = json.dumps(self.data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, self.path)


def _entry(spec: RemoteFile, *, nbytes: int, sha256: str, etag, last_modified, downloaded_at) -> dict:
    return {
        "dataset": spec.dataset,
        "tier": spec.tier,
        "provider": spec.provider,
        "url": spec.url,
        "path": spec.relpath,
        "bytes": nbytes,
        "etag": etag,
        "last_modified": last_modified,
        "sha256": sha256,
        "downloaded_at": downloaded_at,
    }


def note_existing(manifest: Manifest, spec: RemoteFile, final: Path) -> None:
    """Record a file that is already on disk, hashing it when the manifest lacks it."""
    current = manifest.get(spec.file_id)
    size = final.stat().st_size
    if (
        current
        and current.get("bytes") == size
        and current.get("sha256")
        and current.get("path") == spec.relpath
        and current.get("url") == spec.url
    ):
        return
    note_existing_hash = _hash_file(final)
    _entry_downloaded = None if current is None else current.get("downloaded_at")
    manifest.update(
        spec.file_id,
        _entry(
            spec,
            nbytes=size,
            sha256=note_existing_hash,
            etag=None if current is None else current.get("etag"),
            last_modified=None if current is None else current.get("last_modified"),
            downloaded_at=_entry_downloaded,
        ),
    )


def plan_action(final: Path) -> str:
    if final.is_file():
        return "skip"
    part = part_path(final)
    if part.is_file() and part.stat().st_size > 0:
        return "resume"
    return "download"


def format_plan(action: str, spec: RemoteFile, final: Path) -> str:
    return f"{action}  tier={spec.tier}  {spec.file_id}\n  url: {spec.url}\n  dest: {final}"


def format_list(selected: tuple[RemoteFile, ...], info: dict[str, DatasetInfo]) -> str:
    lines: list[str] = []
    seen: list[str] = []
    by_dataset: dict[str, list[RemoteFile]] = {}
    for spec in selected:
        by_dataset.setdefault(spec.dataset, []).append(spec)
        if spec.dataset not in seen:
            seen.append(spec.dataset)
    for key in seen:
        group = by_dataset[key]
        meta = info[key]
        lines.append(
            f"{meta.key}  tier={meta.tier}  provider={meta.provider}  files={len(group)}"
        )
        lines.append(f"  {meta.title}. {meta.notes}")
        for spec in group:
            lines.append(f"  {spec.file_id}")
            lines.append(f"    path: {spec.relpath}")
            lines.append(f"    url: {spec.url}")
    lines.append(f"{len(selected)} files")
    return "\n".join(lines)


def parse_tiers(value: str) -> set[int]:
    text = value.strip().lower()
    if text == "all":
        return {1, 2, 3}
    tiers: set[int] = set()
    for part in text.split(","):
        item = part.strip()
        if item not in {"1", "2", "3"}:
            raise EnrichmentError("tier must be 1, 2, 3, or all")
        tiers.add(int(item))
    if not tiers:
        raise EnrichmentError("tier must be 1, 2, 3, or all")
    return tiers


def parse_selectors(values: list[str] | None) -> set[str] | None:
    if not values:
        return None
    selected: set[str] = set()
    for value in values:
        for part in value.split(","):
            item = part.strip()
            if item:
                selected.add(item)
    return selected or None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m analysis.enrichment",
        description=(
            "Download TSE and IBGE enrichment files into a folder that stays "
            "separate from the Round 1 and Round 2 archives."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python -m analysis.enrichment --list\n"
            "  python -m analysis.enrichment --dry-run --tier 1 "
            f'--dest "{EXAMPLE_DEST}"\n'
            "  python -m analysis.enrichment --tier 1 "
            f'--dest "{EXAMPLE_DEST}"\n'
            "  python -m analysis.enrichment --dataset perfil_eleitor_secao_2026_AC "
            f'--dest "{EXAMPLE_DEST}"\n'
            "\n"
            "Windows cmd and PowerShell use the same quoted --dest path. "
            "Run the command from the repository root after "
            "python -m pip install -r requirements.txt."
        ),
    )
    parser.add_argument(
        "--dest",
        "--root",
        type=Path,
        default=None,
        help=f'Download root. Example: "{EXAMPLE_DEST}"',
    )
    parser.add_argument(
        "--tier",
        default=None,
        help="1, 2, 3, all, or a comma-separated list such as 1,2",
    )
    parser.add_argument(
        "--dataset",
        action="append",
        default=None,
        help="Dataset key or single file id. Repeat the flag, or pass a comma-separated list.",
    )
    parser.add_argument("--list", action="store_true", help="Print the catalog and exit")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print URLs, destination paths, and skip/resume actions without downloading",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Download again even when the completed file is already present",
    )
    parser.add_argument("--jobs", type=int, default=DEFAULT_JOBS, help="Parallel downloads (default 2)")
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL_S,
        help="Seconds between starting downloads (default 0.25)",
    )
    parser.add_argument("--retries", type=int, default=DEFAULT_ATTEMPTS, help="Attempts per file (default 5)")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_READ_TIMEOUT_S,
        help="Read timeout in seconds (default 120)",
    )
    return parser


def _choose(tiers: set[int] | None, selectors: set[str] | None) -> tuple[RemoteFile, ...]:
    try:
        return select_files(tiers=tiers, datasets_or_files=selectors)
    except KeyError as exc:
        raise EnrichmentError(
            f"Unknown dataset: {exc}. Run --list to see dataset keys and file ids."
        ) from exc


def _run_one(
    spec: RemoteFile,
    final: Path,
    *,
    client: httpx.Client,
    manifest: Manifest,
    force: bool,
    attempts: int,
    sleeper: Sleeper,
    rng: random.Random,
    interval: float,
    gate: threading.Lock,
    last_start: list[float],
    print_lock: threading.Lock,
) -> Outcome:
    action = plan_action(final)
    if action == "skip" and not force:
        note_existing(manifest, spec, final)
        with print_lock:
            print(format_plan("skip", spec, final), flush=True)
        return Outcome(spec.file_id, "skip")
    if interval > 0:
        with gate:
            wait = interval - (time.monotonic() - last_start[0])
            if wait > 0:
                sleeper(wait)
            last_start[0] = time.monotonic()
    try:
        meta = transfer(client, spec.url, final, attempts=attempts, sleeper=sleeper, rng=rng)
    except (FatalDownloadError, EnrichmentError) as exc:
        with print_lock:
            print(format_plan("fail", spec, final), flush=True)
            print(f"  error: {exc}", file=sys.stderr, flush=True)
        return Outcome(spec.file_id, "fail", str(exc))
    manifest.update(
        spec.file_id,
        _entry(
            spec,
            nbytes=meta.nbytes,
            sha256=meta.sha256,
            etag=meta.etag,
            last_modified=meta.last_modified,
            downloaded_at=utc_now_iso(),
        ),
    )
    done = "resume" if meta.resumed else "download"
    with print_lock:
        print(format_plan(done, spec, final), flush=True)
    return Outcome(spec.file_id, done)


def run_selection(
    selected: tuple[RemoteFile, ...],
    root: Path,
    *,
    client: httpx.Client | None,
    force: bool,
    jobs: int,
    interval: float,
    attempts: int,
    sleeper: Sleeper,
    rng: random.Random,
    dry_run: bool,
) -> list[Outcome]:
    if dry_run:
        outcomes = []
        for spec in selected:
            final = local_path(root, spec)
            action = plan_action(final)
            print(format_plan(action, spec, final), flush=True)
            outcomes.append(Outcome(spec.file_id, action))
        print(f"{len(outcomes)} files", flush=True)
        return outcomes

    root.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(root)
    gate = threading.Lock()
    print_lock = threading.Lock()
    last_start = [0.0]
    outcomes: list[Outcome] = []

    def work(spec: RemoteFile, worker_rng: random.Random) -> Outcome:
        if client is None:
            raise EnrichmentError("no HTTP client")
        return _run_one(
            spec,
            local_path(root, spec),
            client=client,
            manifest=manifest,
            force=force,
            attempts=attempts,
            sleeper=sleeper,
            rng=worker_rng,
            interval=interval,
            gate=gate,
            last_start=last_start,
            print_lock=print_lock,
        )

    if jobs == 1 or len(selected) <= 1:
        for index, spec in enumerate(selected):
            outcomes.append(work(spec, random.Random(rng.randrange(1, 2**31) + index)))
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = []
            for index, spec in enumerate(selected):
                worker_rng = random.Random(rng.randrange(1, 2**31) + index)
                futures.append(pool.submit(work, spec, worker_rng))
            for future in as_completed(futures):
                outcomes.append(future.result())
    counts = {"download": 0, "resume": 0, "skip": 0, "fail": 0}
    for outcome in outcomes:
        counts[outcome.action] = counts.get(outcome.action, 0) + 1
    print(
        "done: {download} downloaded, {resume} resumed, {skip} skipped, {fail} failed".format(
            **counts
        ),
        flush=True,
    )
    return outcomes


def _quiet_broken_pipe() -> None:
    """Drop a closed stdout so a pipe to ``head`` does not print a traceback."""
    try:
        sys.stdout.close()
    except BrokenPipeError:
        pass
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        return
    try:
        os.dup2(devnull, 1)
    except OSError:
        pass
    finally:
        os.close(devnull)


def main(
    argv: list[str] | None = None,
    *,
    client: httpx.Client | None = None,
    sleeper: Sleeper = time.sleep,
    rng: random.Random | None = None,
) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    rng = rng or random.Random()
    if args.jobs < 1:
        print("error: --jobs must be at least 1", file=sys.stderr)
        return 2
    if args.retries < 1:
        print("error: --retries must be at least 1", file=sys.stderr)
        return 2
    if args.interval < 0:
        print("error: --interval must be zero or positive", file=sys.stderr)
        return 2
    try:
        tiers = parse_tiers(args.tier) if args.tier else None
        selectors = parse_selectors(args.dataset)
    except EnrichmentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.list:
        try:
            selected = _choose(tiers, selectors) if (tiers or selectors) else select_files()
        except EnrichmentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        info = {item.key: item for item in datasets()}
        print(format_list(selected, info))
        return 0

    if args.dest is None:
        print(f'error: --dest is required. Example: --dest "{EXAMPLE_DEST}"', file=sys.stderr)
        return 2
    if tiers is None and selectors is None:
        print("error: pass --tier or --dataset. --list prints the catalog.", file=sys.stderr)
        return 2
    try:
        root = check_dest(args.dest)
        selected = _choose(tiers, selectors)
    except (DestRefused, EnrichmentError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not selected:
        print("error: the selection is empty.", file=sys.stderr)
        return 2

    owned_client = False
    active = client
    if not args.dry_run and active is None:
        owned_client = True
        active = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"},
            timeout=httpx.Timeout(30.0, read=args.timeout, write=30.0, pool=30.0),
            follow_redirects=True,
            trust_env=True,
        )
    try:
        outcomes = run_selection(
            selected,
            root,
            client=active,
            force=args.force,
            jobs=args.jobs,
            interval=0.0 if args.dry_run else args.interval,
            attempts=args.retries,
            sleeper=sleeper,
            rng=rng,
            dry_run=args.dry_run,
        )
    finally:
        if owned_client and active is not None:
            active.close()
    if args.dry_run:
        return 0
    if any(item.action == "fail" for item in outcomes):
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        _quiet_broken_pipe()
        raise SystemExit(0)

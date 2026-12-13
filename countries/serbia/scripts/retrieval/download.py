"""Download Serbian election history and enrichment files into an isolated folder.

Port of brazil_election_scraper's analysis/enrichment/download.py (stdlib only,
no httpx), plus --shard K/N so one bulk run can be split across workers or
machines.

Completed files are left in place. A new download is written to "*.part" and
renamed onto the destination only after the byte count and the format check
pass. A later run continues a "*.part" file when the server honours HTTP Range.

Live archive folders (data/live, data_r1*, data_r2*, raw, historical,
izborna-analiza, anything holding archive.sqlite3 / night.sqlite /
rik_logger.sqlite) and the code checkout are refused as destinations; only
<repo>/data/enrichment or a folder outside the checkout is accepted.

Run from the repository root::

    python -m retrieval --list
    python -m retrieval --dry-run --tier 1 --dest countries/serbia/data/enrichment
    python -m retrieval --tier all --shard 0/3 --dest "E:\\Serbiaelection data\\enrichment"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Iterator, Protocol

from retrieval.catalog import DatasetInfo, RemoteFile, approx_bytes, datasets, select_files

EXAMPLE_DEST = r"E:\Serbiaelection data\enrichment"
EXAMPLE_DEST_POSIX = "countries/serbia/data/enrichment"
USER_AGENT = "serbia-election-retrieval/0.2 (research downloader)"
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
LOCK_STALE_S = 120.0

_PROTECTED_DIRS = frozenset({"raw", "logs", "live", "historical", "izborna-analiza", "status"})
_ARCHIVE_FILES = frozenset({
    "archive.sqlite3", "archive.sqlite3-wal", "archive.sqlite3-shm", "archive.sqlite3-journal",
    "night.sqlite", "rik_logger.sqlite", "snapshots.jsonl",
})
_ARCHIVE_ROOT_NAMES = frozenset({"serbiaelection data"})
_CODE_DIRS = frozenset({"src", "analysis", "tests", "docs", "scripts", "notes", ".git", ".cursor"})
_CONTENT_RANGE_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)
_DATED_ARCHIVE_RE = re.compile(r"r[12]_\d{8}\Z")

Sleeper = Callable[[float], None]


class EnrichmentError(Exception):
    """Base error for the downloader."""


class DestRefused(EnrichmentError):
    """The destination would write into an election archive or the checkout."""


class RetryableError(EnrichmentError):
    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class FatalDownloadError(EnrichmentError):
    """A transfer failed and retrying it will not help."""


# --------------------------------------------------------------------------- transport
class Response(Protocol):
    status: int
    headers: dict

    def iter_bytes(self, size: int) -> Iterator[bytes]: ...
    def close(self) -> None: ...


class Transport(Protocol):
    def open(self, method: str, url: str, headers: dict, timeout: float) -> Response: ...


class _UrllibResponse:
    def __init__(self, raw, status: int, headers) -> None:
        self._raw = raw
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}

    def iter_bytes(self, size: int) -> Iterator[bytes]:
        if self._raw is None:
            return
        while True:
            chunk = self._raw.read(size)
            if not chunk:
                return
            yield chunk

    def close(self) -> None:
        if self._raw is not None:
            try:
                self._raw.close()
            except Exception:
                pass


class UrllibTransport:
    def __init__(self, read_timeout: float = DEFAULT_READ_TIMEOUT_S) -> None:
        self.read_timeout = read_timeout

    def open(self, method: str, url: str, headers: dict, timeout: float) -> Response:
        hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"}
        hdrs.update(headers)
        req = urllib.request.Request(url, headers=hdrs, method=method)
        try:
            raw = urllib.request.urlopen(req, timeout=timeout or self.read_timeout)
            return _UrllibResponse(raw, raw.status, raw.headers)
        except urllib.error.HTTPError as exc:
            return _UrllibResponse(exc, exc.code, exc.headers)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            raise RetryableError(f"connection error: {exc}") from exc


@dataclass(frozen=True)
class FetchMeta:
    sha256: str
    nbytes: int
    etag: str | None
    last_modified: str | None
    resumed: bool


@dataclass(frozen=True)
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
    """Country root: <workspace>/countries/serbia (holds scripts/ and data/)."""
    return Path(__file__).resolve().parents[2]


def workspace_root(country_root: Path | None = None) -> Path | None:
    """Multi-country workspace root (<workspace> above countries/<nation>), if any."""
    root = (country_root or repo_root()).resolve()
    if root.parent.name == "countries":
        return root.parent.parent
    return None


def part_path(final: Path) -> Path:
    return final.with_name(final.name + ".part")


def incoming_path(final: Path) -> Path:
    return final.with_name(final.name + ".part.incoming")


def local_path(root: Path, spec: RemoteFile) -> Path:
    relative = Path(spec.relpath)
    if relative.is_absolute() or ".." in relative.parts:
        raise EnrichmentError(f"Unsafe relative path: {spec.relpath}")
    return root.joinpath(*relative.parts)


# --------------------------------------------------------------------------- guardrails
def _blocked_component(name: str) -> bool:
    low = name.lower()
    if low in _PROTECTED_DIRS or low in _ARCHIVE_FILES:
        return True
    if low.startswith("data_r1") or low.startswith("data_r2"):
        return True
    return bool(_DATED_ARCHIVE_RE.fullmatch(low))


def check_dest(dest: Path, *, root: Path | None = None) -> Path:
    r"""Resolve dest or refuse it.

    Allowed: <repo>/data/enrichment (data/ is git-ignored) and any folder
    outside the checkout that is not an election-archive folder, for example
    E:\Serbiaelection data\enrichment.
    """
    repo = (root or repo_root()).resolve()
    resolved = dest.expanduser().resolve(strict=False)
    ws = workspace_root(repo)
    if ws is not None:
        try:
            resolved.relative_to(repo)
        except ValueError:
            try:
                resolved.relative_to(ws)
            except ValueError:
                pass
            else:
                raise DestRefused(
                    f"Refusing {resolved}: inside this repository only "
                    f"{repo / 'data' / 'enrichment'} is allowed (e.g. --dest {EXAMPLE_DEST_POSIX} from the repository root)"
                )
    try:
        rel = resolved.relative_to(repo)
    except ValueError:
        rel = None
    if rel is not None:
        parts = [p.lower() for p in rel.parts]
        if len(parts) < 2 or parts[0] != "data" or parts[1] != "enrichment":
            raise DestRefused(
                f"Refusing {resolved}: inside the checkout only data/enrichment is allowed "
                f"(e.g. --dest {EXAMPLE_DEST_POSIX}), or pass a folder outside it such as {EXAMPLE_DEST}"
            )
    if resolved.exists() and not resolved.is_dir():
        raise DestRefused(f"{resolved} is a file. Pass a directory.")
    parts = [p.lower() for p in resolved.parts]
    if parts and parts[-1] in _ARCHIVE_FILES:
        raise DestRefused(f"Refusing {resolved}. That name belongs to the election archive.")
    if "enrichment" in parts:
        prefix = parts[: parts.index("enrichment")]
    else:
        prefix = parts
        if parts and parts[-1] in _ARCHIVE_ROOT_NAMES:
            raise DestRefused(f"Refusing the archive root {resolved}. Downloads belong in {EXAMPLE_DEST}")
        if len(parts) >= 2 and parts[-2] in _ARCHIVE_ROOT_NAMES:
            raise DestRefused(f"Refusing {resolved}, beside the election archive. Use {EXAMPLE_DEST}")
    for part in prefix:
        if _blocked_component(part):
            raise DestRefused(
                f"Refusing {resolved} because '{part}' is an election-archive folder. Use {EXAMPLE_DEST}"
            )
    if rel is not None and any(p in _CODE_DIRS for p in [x.lower() for x in rel.parts]):
        raise DestRefused(f"Refusing {resolved}: that is source code, not a download folder.")
    for marker in ("archive.sqlite3", "night.sqlite", "rik_logger.sqlite"):
        if (resolved / marker).exists():
            raise DestRefused(f"Refusing {resolved} because it already holds {marker}.")
    return resolved


# --------------------------------------------------------------------------- transfer helpers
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
    if value is None or not str(value).strip().isdigit():
        return None
    return int(str(value).strip())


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
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def sniff_ok(path: Path, expect: str) -> bool:
    """Leading-bytes check, so an HTML error page served as 200 never becomes a final file."""
    with path.open("rb") as handle:
        head = handle.read(64)
    body = head.lstrip(b"\xef\xbb\xbf").lstrip()
    looks_html = body[:15].lower().startswith((b"<!doctype html", b"<html", b"<?xml"))
    if expect == "zip":
        return head.startswith(b"PK\x03\x04")
    if expect == "ole":
        return head.startswith(b"\xd0\xcf\x11\xe0")
    if expect == "pdf":
        return head.startswith(b"%PDF")
    if expect == "gpkg":
        return head.startswith(b"SQLite format 3\x00")
    if expect == "json":
        return body[:1] in (b"{", b"[") and not looks_html
    if expect == "csv":
        return bool(body) and not looks_html and body[:1] != b"<"
    return True


def _write_chunks(handle, response: Response, digest) -> None:
    for chunk in response.iter_bytes(CHUNK):
        if not chunk:
            continue
        handle.write(chunk)
        digest.update(chunk)
    handle.flush()
    os.fsync(handle.fileno())


def _write_full(response: Response, part: Path, incoming: Path, etag, last_modified, total) -> FetchMeta:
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


def _head_length(transport: Transport, url: str, timeout: float) -> int | None:
    response = transport.open("HEAD", url, {}, timeout)
    try:
        if response.status != 200:
            return None
        return _int_header(response.headers.get("content-length"))
    finally:
        response.close()


def _append_range(response, part, incoming, existing, etag, last_modified, content_range, content_length) -> FetchMeta:
    start, total = _parse_content_range(content_range)
    if start is None:
        raise RetryableError("HTTP 206 without a Content-Range")
    if start == 0 and existing > 0:
        return _write_full(response, part, incoming, etag, last_modified, _int_header(content_length) or total)
    if start != existing:
        raise RetryableError(f"range starts at {start}, local partial is {existing} bytes")
    digest = hashlib.sha256()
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


def _one_request(transport: Transport, url: str, part: Path, incoming: Path, timeout: float) -> FetchMeta:
    existing = part.stat().st_size if part.is_file() else 0
    headers: dict[str, str] = {}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    response = transport.open("GET", url, headers, timeout)
    try:
        status = response.status
        etag = response.headers.get("etag")
        last_modified = response.headers.get("last-modified")
        if status in RETRY_STATUSES:
            raise RetryableError(f"HTTP {status}", retry_after=parse_retry_after(response.headers.get("retry-after")))
        try:
            if status == 200:
                return _write_full(response, part, incoming, etag, last_modified,
                                   _int_header(response.headers.get("content-length")))
            if status == 206:
                return _append_range(response, part, incoming, existing, etag, last_modified,
                                     response.headers.get("content-range"), response.headers.get("content-length"))
        except (socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            if isinstance(exc, RetryableError):
                raise
            raise RetryableError(f"connection error during body: {exc}") from exc
        if status != 416:
            raise FatalDownloadError(f"HTTP {status} for {url}")
    finally:
        response.close()
    total = _head_length(transport, url, timeout)
    if total is not None and existing == total and existing > 0:
        return FetchMeta(_hash_file(part), existing, None, None, resumed=True)
    _discard_temp(part)
    raise RetryableError("server rejected the byte range")


def transfer(transport: Transport, url: str, final: Path, *, attempts: int, sleeper: Sleeper,
             rng: random.Random, expect: str = "any", timeout: float = DEFAULT_READ_TIMEOUT_S) -> FetchMeta:
    """Download url to final via a *.part file. The rename is atomic."""
    final.parent.mkdir(parents=True, exist_ok=True)
    part, incoming = part_path(final), incoming_path(final)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            meta = _one_request(transport, url, part, incoming, timeout)
            if not sniff_ok(part, expect):
                _discard_temp(part)
                raise RetryableError(f"unexpected content for a {expect} file (HTML error page?)")
        except RetryableError as exc:
            last_error = exc
            if attempt + 1 >= attempts:
                break
            sleeper(backoff_seconds(attempt, rng, exc.retry_after))
            continue
        os.replace(part, final)
        _discard_temp(incoming)
        return meta
    raise FatalDownloadError(f"{url}: {last_error or 'download failed'}")


# --------------------------------------------------------------------------- manifest
class _FileLock:
    """Cross-process lock (O_EXCL lock file) so parallel shard runs share one manifest.json."""

    def __init__(self, path: Path, sleeper: Sleeper = time.sleep) -> None:
        self.path = path
        self.sleeper = sleeper

    def __enter__(self):
        deadline = time.monotonic() + 60.0
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {utc_now_iso()}".encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE_S:
                        self.path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    raise EnrichmentError(f"manifest lock {self.path} is held; remove it if no run is active")
                time.sleep(0.05)

    def __exit__(self, *exc) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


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
        if not isinstance(loaded.get("files"), dict):
            loaded["files"] = {}
        loaded["version"] = MANIFEST_VERSION
        return loaded

    def get(self, file_id: str) -> dict | None:
        with self._lock:
            entry = self.data["files"].get(file_id)
            return dict(entry) if isinstance(entry, dict) else None

    def update(self, file_id: str, entry: dict) -> None:
        with self._lock, _FileLock(self.path.with_name(self.path.name + ".lock")):
            self.data = self._load()  # pick up entries written by other shard processes
            self.data["version"] = MANIFEST_VERSION
            self.data["updated_at"] = utc_now_iso()
            self.data["files"][file_id] = entry
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            temporary.write_text(json.dumps(self.data, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                                 encoding="utf-8")
            os.replace(temporary, self.path)


def _entry(spec: RemoteFile, *, nbytes: int, sha256: str, etag, last_modified, downloaded_at, shard=None) -> dict:
    return {
        "dataset": spec.dataset, "tier": spec.tier, "provider": spec.provider, "url": spec.url,
        "path": spec.relpath, "bytes": nbytes, "etag": etag, "last_modified": last_modified,
        "sha256": sha256, "downloaded_at": downloaded_at, "shard": shard,
    }


def note_existing(manifest: Manifest, spec: RemoteFile, final: Path) -> None:
    """Record a file already on disk, hashing it when the manifest lacks it."""
    current = manifest.get(spec.file_id)
    size = final.stat().st_size
    if current and current.get("bytes") == size and current.get("sha256") and current.get("path") == spec.relpath \
            and current.get("url") == spec.url:
        return
    manifest.update(spec.file_id, _entry(
        spec, nbytes=size, sha256=_hash_file(final),
        etag=None if current is None else current.get("etag"),
        last_modified=None if current is None else current.get("last_modified"),
        downloaded_at=None if current is None else current.get("downloaded_at"),
        shard=None if current is None else current.get("shard"),
    ))


# --------------------------------------------------------------------------- selection / CLI
def plan_action(final: Path) -> str:
    if final.is_file():
        return "skip"
    part = part_path(final)
    if part.is_file() and part.stat().st_size > 0:
        return "resume"
    return "download"


def _fmt_bytes(n: int | None) -> str:
    if not n:
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return "?"


def format_plan(action: str, spec: RemoteFile, final: Path) -> str:
    return f"{action}  tier={spec.tier}  {spec.file_id}  (~{_fmt_bytes(approx_bytes(spec))})\n  url: {spec.url}\n  dest: {final}"


def format_list(selected: tuple[RemoteFile, ...], info: dict[str, DatasetInfo]) -> str:
    lines: list[str] = []
    order: list[str] = []
    groups: dict[str, list[RemoteFile]] = {}
    for spec in selected:
        if spec.dataset not in groups:
            order.append(spec.dataset)
        groups.setdefault(spec.dataset, []).append(spec)
    for key in order:
        group, meta = groups[key], info[key]
        size = sum(approx_bytes(s) or 0 for s in group)
        lines.append(f"{meta.key}  tier={meta.tier}  provider={meta.provider}  files={len(group)}  ~{_fmt_bytes(size)}")
        lines.append(f"  {meta.title}. {meta.notes}")
        for spec in group:
            lines.append(f"  {spec.file_id}")
            lines.append(f"    path: {spec.relpath}")
            lines.append(f"    url: {spec.url}")
    total = sum(approx_bytes(s) or 0 for s in selected)
    lines.append(f"{len(selected)} files, ~{_fmt_bytes(total)}")
    return "\n".join(lines)


def parse_tiers(value: str) -> set[int]:
    text = value.strip().lower()
    if text == "all":
        return {1, 2, 3}
    tiers: set[int] = set()
    for part in text.split(","):
        item = part.strip()
        if item == "all":
            return {1, 2, 3}
        if item not in {"1", "2", "3"}:
            raise EnrichmentError("tier must be 1, 2, 3, all, or a comma-separated list such as 1,3")
        tiers.add(int(item))
    if not tiers:
        raise EnrichmentError("tier must be 1, 2, 3, or all")
    return tiers


def parse_selectors(values: list[str] | None) -> set[str] | None:
    if not values:
        return None
    selected = {item.strip() for value in values for item in value.split(",") if item.strip()}
    return selected or None


def parse_shard_spec(spec: str) -> tuple[set[int], int]:
    """Same grammar as rik_scraper.sharding.parse_shard_spec: "1/3" or "0,2/3"."""
    raw = (spec or "").strip()
    if raw.count("/") != 1:
        raise EnrichmentError(f"invalid --shard {spec!r}; expected K/N such as 0/3 or 0,2/3")
    ids_part, n_part = raw.split("/")
    try:
        n = int(n_part)
        ids = {int(p) for p in ids_part.split(",") if p.strip()}
    except ValueError:
        raise EnrichmentError(f"invalid --shard {spec!r}; indices must be integers") from None
    if n < 1 or not ids or any(i < 0 or i >= n for i in ids):
        raise EnrichmentError(f"invalid --shard {spec!r}; need N >= 1 and 0 <= K < N")
    return ids, n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m retrieval",
        description="Download Serbian ballot-box history, census and boundary files into a folder that stays "
                    "separate from the live election-night archives.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python -m retrieval --list\n"
            "  python -m retrieval --list --tier 3\n"
            f"  python -m retrieval --dry-run --tier 1 --dest {EXAMPLE_DEST_POSIX}\n"
            f'  python -m retrieval --tier all --dest "{EXAMPLE_DEST}"\n'
            f'  python -m retrieval --tier all --shard 1/3 --dest "{EXAMPLE_DEST}"\n'
            f"  python -m retrieval --dataset rzs_codebooks,gadm41_srb --dest {EXAMPLE_DEST_POSIX}\n"
            "\nWindows cmd and PowerShell use the same quoted --dest path. Stdlib only (Python 3.10+)."
        ),
    )
    parser.add_argument("--dest", "--root", type=Path, default=None, help=f'Download root. Example: "{EXAMPLE_DEST}"')
    parser.add_argument("--tier", default=None, help="1, 2, 3, all, or a comma-separated list such as 1,3")
    parser.add_argument("--dataset", action="append", default=None,
                        help="Dataset key or single file id. Repeat the flag, or pass a comma-separated list.")
    parser.add_argument("--shard", default=None,
                        help="K/N: take only files with crc32(file_id) %% N == K (split one run over N workers)")
    parser.add_argument("--list", action="store_true", help="Print the catalog (after filters) and exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print URLs, destination paths, and skip/resume actions without downloading")
    parser.add_argument("--force", action="store_true", help="Download again even when the file is present")
    parser.add_argument("--jobs", type=int, default=DEFAULT_JOBS, help="Parallel downloads (default 2)")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S,
                        help="Seconds between starting downloads (default 0.25)")
    parser.add_argument("--retries", type=int, default=DEFAULT_ATTEMPTS, help="Attempts per file (default 5)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_READ_TIMEOUT_S, help="Read timeout in seconds (default 120)")
    return parser


def _choose(tiers, selectors, shard) -> tuple[RemoteFile, ...]:
    try:
        return select_files(tiers=tiers, datasets_or_files=selectors, shard=shard)
    except KeyError as exc:
        raise EnrichmentError(f"Unknown dataset: {exc}. Run --list to see dataset keys and file ids.") from exc


def _run_one(spec, final, *, transport, manifest, force, attempts, sleeper, rng, interval, gate, last_start,
             print_lock, timeout, shard_label) -> Outcome:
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
        meta = transfer(transport, spec.url, final, attempts=attempts, sleeper=sleeper, rng=rng,
                        expect=spec.expect, timeout=timeout)
    except EnrichmentError as exc:
        with print_lock:
            print(format_plan("fail", spec, final), flush=True)
            print(f"  error: {exc}", file=sys.stderr, flush=True)
        return Outcome(spec.file_id, "fail", str(exc))
    manifest.update(spec.file_id, _entry(spec, nbytes=meta.nbytes, sha256=meta.sha256, etag=meta.etag,
                                         last_modified=meta.last_modified, downloaded_at=utc_now_iso(),
                                         shard=shard_label))
    done = "resume" if meta.resumed else "download"
    with print_lock:
        print(format_plan(done, spec, final), flush=True)
    return Outcome(spec.file_id, done)


def run_selection(selected, root: Path, *, transport, force, jobs, interval, attempts, sleeper, rng, dry_run,
                  timeout=DEFAULT_READ_TIMEOUT_S, shard_label=None) -> list[Outcome]:
    if dry_run:
        outcomes = []
        for spec in selected:
            final = local_path(root, spec)
            action = plan_action(final)
            print(format_plan(action, spec, final), flush=True)
            outcomes.append(Outcome(spec.file_id, action))
        total = sum(approx_bytes(s) or 0 for s in selected)
        print(f"{len(outcomes)} files, ~{_fmt_bytes(total)}", flush=True)
        return outcomes
    root.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(root)
    gate, print_lock, last_start = threading.Lock(), threading.Lock(), [0.0]
    outcomes: list[Outcome] = []

    def work(spec, worker_rng):
        return _run_one(spec, local_path(root, spec), transport=transport, manifest=manifest, force=force,
                        attempts=attempts, sleeper=sleeper, rng=worker_rng, interval=interval, gate=gate,
                        last_start=last_start, print_lock=print_lock, timeout=timeout, shard_label=shard_label)

    if jobs == 1 or len(selected) <= 1:
        for index, spec in enumerate(selected):
            outcomes.append(work(spec, random.Random(rng.randrange(1, 2**31) + index)))
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(work, spec, random.Random(rng.randrange(1, 2**31) + i))
                       for i, spec in enumerate(selected)]
            for future in as_completed(futures):
                outcomes.append(future.result())
    counts = {"download": 0, "resume": 0, "skip": 0, "fail": 0}
    for outcome in outcomes:
        counts[outcome.action] = counts.get(outcome.action, 0) + 1
    print("done: {download} downloaded, {resume} resumed, {skip} skipped, {fail} failed".format(**counts), flush=True)
    return outcomes


def _quiet_broken_pipe() -> None:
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


def main(argv: list[str] | None = None, *, transport: Transport | None = None, sleeper: Sleeper = time.sleep,
         rng: random.Random | None = None, root_override: Path | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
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
        shard = parse_shard_spec(args.shard) if args.shard else None
    except EnrichmentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    shard_label = None if shard is None else f"{','.join(map(str, sorted(shard[0])))}/{shard[1]}"

    if args.list:
        try:
            selected = _choose(tiers, selectors, shard)
        except EnrichmentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(format_list(selected, {d.key: d for d in datasets()}))
        return 0
    if args.dest is None:
        print(f'error: --dest is required. Example: --dest "{EXAMPLE_DEST}" or --dest {EXAMPLE_DEST_POSIX}',
              file=sys.stderr)
        return 2
    if tiers is None and selectors is None:
        print("error: pass --tier or --dataset. --list prints the catalog.", file=sys.stderr)
        return 2
    try:
        dest = args.dest if args.dest.is_absolute() else Path.cwd() / args.dest
        root = check_dest(dest, root=root_override)
        selected = _choose(tiers, selectors, shard)
    except EnrichmentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not selected:
        print("error: the selection is empty.", file=sys.stderr)
        return 2
    if shard_label:
        print(f"shard {shard_label}: {len(selected)} files", flush=True)
    active = transport or (None if args.dry_run else UrllibTransport(args.timeout))
    outcomes = run_selection(selected, root, transport=active, force=args.force, jobs=args.jobs,
                             interval=0.0 if args.dry_run else args.interval, attempts=args.retries,
                             sleeper=sleeper, rng=rng, dry_run=args.dry_run, timeout=args.timeout,
                             shard_label=shard_label)
    if args.dry_run:
        return 0
    return 1 if any(o.action == "fail" for o in outcomes) else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        _quiet_broken_pipe()
        raise SystemExit(0)

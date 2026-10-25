"""Pack a collector data folder into a zip beside it.

The database log (``-wal``) is folded into ``archive.sqlite3`` first, so the
zip stands on its own. Ballot binaries are stored as-is; the database and
JSON are lightly compressed. A second Ctrl+C leaves the folder untouched.
"""

from __future__ import annotations

import glob
import os
import shutil
import sqlite3
import sys
import time
import zipfile
from pathlib import Path


class PackError(Exception):
    """The folder cannot be zipped."""


def zip_data_dir(data_dir: Path, *, emit=print) -> Path:
    """Write ``<folder>.zip`` next to ``data_dir``. Return the zip path."""
    data_dir = Path(data_dir)
    if not data_dir.is_dir():
        raise PackError(f"No data folder at {data_dir}")

    folder_name = data_dir.name or "archive"
    dest = data_dir.parent / f"{folder_name}.zip"
    if _is_inside(dest, data_dir):
        raise PackError(f"Refusing to write the zip inside {data_dir}")

    checkpoint_ok = _checkpoint_sqlite(data_dir / "archive.sqlite3")
    files = _archive_files(data_dir, include_wal=not checkpoint_ok)
    if not files:
        raise PackError(f"{data_dir} has nothing to zip.")

    total = 0
    for path in files:
        try:
            total += path.stat().st_size
        except OSError as exc:
            raise PackError(f"Could not read {path}: {exc}") from exc
    free = _free_bytes(dest.parent)
    if free is not None and free < total:
        raise PackError(
            f"Not enough free space to zip {data_dir} "
            f"(about {total / 1024**3:.1f} GB needed, {free / 1024**3:.1f} GB free). "
            "The folder itself is unchanged."
        )

    emit(
        f"Creating a zip beside this folder ({len(files):,} files, "
        f"{total / 1024**3:.1f} GB). Press Ctrl+C to skip; the folder stays."
    )
    partial = dest.with_name(dest.name + ".partial")
    written = 0
    started = time.monotonic()
    last_report = started
    try:
        with zipfile.ZipFile(partial, "w", allowZip64=True) as archive:
            for index, path in enumerate(files, start=1):
                rel = path.relative_to(data_dir).as_posix()
                archive.write(
                    path,
                    f"{folder_name}/{rel}",
                    compress_type=_compress_type(path),
                    compresslevel=1,
                )
                try:
                    written += path.stat().st_size
                except OSError:
                    pass
                now = time.monotonic()
                if now - last_report >= 2:
                    emit(f"  {index:,} / {len(files):,} files, {written / 1024**3:.1f} GB")
                    last_report = now
        os.replace(partial, dest)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    full = dest.resolve()
    emit(f"Zip ready: {full} ({full.stat().st_size / 1024**3:.1f} GB)")
    sys.stdout.flush()
    return dest


def prepare_transfer_inputs(patterns: list[str], *, emit=print) -> list[str]:
    """Expand paths. A ``.zip`` is unpacked into the folder beside it, once.

    The folder is what gets shared: one zip per machine. If that folder is
    already next to the zip, it is left in place.
    """
    prepared: list[str] = []
    for pattern in patterns:
        text = str(pattern)
        if any(ch in text for ch in "*?["):
            matches = sorted(glob.glob(text))
            if not matches:
                raise FileNotFoundError(f"No match for {text!r}")
        else:
            matches = [text]
        for match in matches:
            path = Path(match)
            if path.suffix.lower() == ".zip" and path.is_file():
                prepared.append(str(unpack_transfer_zip(path, emit=emit)))
            else:
                prepared.append(str(path))
    return prepared


def unpack_transfer_zip(zip_path: Path, *, emit=print) -> Path:
    """Unpack a transfer zip next to itself and return the data folder."""
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise PackError(f"No zip at {zip_path}")
    with zipfile.ZipFile(zip_path) as archive:
        dest = _zip_dest(zip_path, archive)
        if (dest / "archive.sqlite3").is_file():
            emit(f"Using {dest}")
            return dest
        parent = zip_path.parent.resolve()
        names = [info.filename for info in archive.infolist() if info.filename]
        for name in names:
            _member_target(parent, name)
        emit(f"Opening {zip_path.name} into {dest}")
        dest.mkdir(parents=True, exist_ok=True)
        files = [info for info in archive.infolist() if not info.is_dir()]
        started = time.monotonic()
        for index, info in enumerate(files, start=1):
            archive.extract(info, parent)
            now = time.monotonic()
            if now - started >= 2:
                emit(f"  {index:,} / {len(files):,} files")
                started = now
    if not (dest / "archive.sqlite3").is_file():
        raise PackError(f"{zip_path} does not contain a data folder.")
    emit(f"Opened {dest}")
    return dest


def _zip_dest(zip_path: Path, archive: zipfile.ZipFile) -> Path:
    roots: set[str] = set()
    top_db = False
    for info in archive.infolist():
        parts = [part for part in info.filename.replace("\\", "/").split("/") if part]
        if not parts or ".." in parts:
            continue
        roots.add(parts[0])
        if parts == ["archive.sqlite3"]:
            top_db = True
    if top_db:
        return zip_path.with_suffix("")
    if len(roots) == 1:
        return zip_path.parent / next(iter(roots))
    raise PackError(f"{zip_path.name} should contain one data folder.")


def _member_target(parent: Path, name: str) -> Path:
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        raise PackError(f"Zip entry escapes the folder: {name}")
    target = (parent / rel).resolve()
    if not _is_inside(target, parent):
        raise PackError(f"Zip entry escapes the folder: {name}")
    return target


def _checkpoint_sqlite(db_path: Path) -> bool:
    """Fold a ``-wal`` file into the database. True when there is nothing left in it."""
    if not db_path.is_file():
        return True
    try:
        conn = sqlite3.connect(str(db_path), timeout=5)
    except sqlite3.Error:
        return False
    try:
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return row is not None and int(row[0]) == 0


def _archive_files(data_dir: Path, *, include_wal: bool) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(data_dir):
        dirnames.sort()
        for name in sorted(filenames):
            if name.endswith("-shm") or name.endswith(".partial") or name == ".write_test":
                continue
            if name.endswith("-wal") and not include_wal:
                continue
            path = Path(dirpath) / name
            if path.is_file():
                found.append(path)
    return found


def _compress_type(path: Path) -> int:
    lower = path.name.lower()
    if lower.endswith("-bu.dat") or lower.endswith(".bu") or lower.endswith(".busa"):
        return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED


def _free_bytes(path: Path) -> int | None:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True

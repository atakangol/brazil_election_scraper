"""Polling-board document links in the RIK CSV (``zapisnik_link``, ``korekcija_dokument_link``).

A cell holds one document per line, ``<label>|<url>``. URLs may contain
Cyrillic and spaces. The path segment before ``/@`` is a PHP uniqid
(13 hex digits: 8 of Unix seconds + 5 of microseconds) written when the
file was uploaded, e.g. ``.../815/417/6ade9d70be16f/@ПО1_<md5>.pdf``
-> 2026-10-26T00:23:12.778607Z. That is a second-level upload clock for the
RG-2 minutes that costs no extra request.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

_UNIQID_RE = re.compile(r"/([0-9a-f]{13})/@", re.IGNORECASE)
# Plausible window for an upload time decoded from a uniqid (guards against
# a random 13-hex segment): 2010-01-01 .. 2100-01-01.
_MIN_EPOCH, _MAX_EPOCH = 1262304000, 4102444800


def parse_doc_links(cell: str | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for line in (cell or "").splitlines():
        line = line.strip()
        if not line or "http" not in line:
            continue
        if "|" in line:
            label, url = line.rsplit("|", 1)
        else:
            label, url = "", line
        url = url.strip()
        if url.startswith("http"):
            out.append((label.strip(), url))
    return out


def uniqid_to_utc(url: str) -> str | None:
    m = _UNIQID_RE.search(url or "")
    if not m:
        return None
    hexs = m.group(1)
    seconds, micros = int(hexs[:8], 16), int(hexs[8:], 16)
    if not (_MIN_EPOCH <= seconds <= _MAX_EPOCH) or micros > 999999:
        return None
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=micros)
    return dt.isoformat(timespec="microseconds").replace("+00:00", "Z")


def earliest_upload_utc(cell: str | None) -> str | None:
    times = [t for _, url in parse_doc_links(cell) if (t := uniqid_to_utc(url))]
    return min(times) if times else None

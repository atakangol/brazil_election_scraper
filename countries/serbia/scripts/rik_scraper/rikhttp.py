"""Tiny stdlib HTTP layer so the scraper runs on a bare Windows Python.

``Fetcher`` is any callable ``(method, url, headers, timeout) -> HttpResponse``;
tests pass a fake one, production uses :func:`urllib_fetch`.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

BASE = "https://www.rik.parlament.gov.rs"
USER_AGENT = "serbia-election-rik-scraper/0.2 (academic research; polite polling)"


@dataclass
class HttpResponse:
    status: int
    headers: dict = field(default_factory=dict)  # lower-case names
    body: bytes = b""
    url: str = ""


Fetcher = Callable[[str, str, dict, float], HttpResponse]


def export_url(election_id: str | int, fmt: int = 2) -> str:
    """``/export-results/{id}/2`` is CSV, ``/1`` is XLSX."""
    return f"{BASE}/export-results/{election_id}/{fmt}"


def quote_url(url: str) -> str:
    """Percent-encode non-ASCII and spaces (RIK document links contain Cyrillic)."""
    parts = urllib.parse.urlsplit(url.strip())
    path = urllib.parse.quote(parts.path, safe="/@%:+,;=-._~!$&'()*")
    query = urllib.parse.quote(parts.query, safe="=&%+/:,;-._~")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


def urllib_fetch(method: str, url: str, headers: dict, timeout: float) -> HttpResponse:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"}
    hdrs.update(headers or {})
    req = urllib.request.Request(quote_url(url), headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read() if method != "HEAD" else b""
            return HttpResponse(resp.status, {k.lower(): v for k, v in resp.headers.items()}, body, resp.geturl())
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return HttpResponse(exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, body, url)


def list_rounds(timeout: float = 30.0, pause: float = 1.0) -> dict[int, dict[str, str]]:
    """RIK's ``POST /get-elections/`` per election type (needs X-Requested-With)."""
    found: dict[int, dict[str, str]] = {}
    for election_type in range(1, 11):
        data = urllib.parse.urlencode({"election_type": election_type}).encode()
        req = urllib.request.Request(
            f"{BASE}/get-elections/",
            data=data,
            headers={
                "User-Agent": USER_AGENT,
                "X-Requested-With": "XMLHttpRequest",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8-sig").strip()
            payload = json.loads(text) if text else {}
            rounds = payload.get("rounds", {}) if isinstance(payload, dict) else {}
            if rounds:
                found[election_type] = {str(k): str(v) for k, v in rounds.items()}
        except Exception as exc:  # network trouble is reported, not fatal
            found[election_type] = {"error": f"{type(exc).__name__}: {exc}"}
        time.sleep(pause)
    return found

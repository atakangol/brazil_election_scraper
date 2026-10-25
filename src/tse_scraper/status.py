"""Per-node heartbeat file, public-IP lookup and optional webhook."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

PUBLIC_IP_URL = "https://api.ipify.org"
WEBHOOK_ENV = "TSE_WEBHOOK_URL"
WEBHOOK_INTERVAL_S = 300.0
STALL_AFTER_S = 120.0


@dataclass
class NodeState:
    node_id: str
    shards: str
    public_ip: str | None = None
    clock_offset_s: float | None = None
    started_mono: float = field(default_factory=time.monotonic)


async def fetch_public_ip(timeout: float = 5.0) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(PUBLIC_IP_URL)
            resp.raise_for_status()
            return resp.text.strip() or None
    except Exception as exc:
        log.warning("Could not fetch public IP: %s", exc)
        return None


def status_path(status_dir: Path, node_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", node_id) or "node"
    return status_dir / f"{safe}.json"


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Write via temp file + rename; never raises (status must not kill the scraper)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        for attempt in range(3):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # Windows: a reader may hold the target open briefly.
                time.sleep(0.1 * (attempt + 1))
        log.warning("Could not replace status file %s", path)
    except Exception as exc:
        log.warning("Status file write failed %s: %s", path, exc)


def summary_line(status: dict[str, Any]) -> str:
    return (
        f"[{status['node_id']} {status['shards']}] done={status['sections_done']} "
        f"sampled={status.get('samples_saved', 0)} "
        f"queue={status['queue_len']} rps={status['req_per_s']} "
        f"limit={status['current_rate_limit']} err5m={status['errors_5m']} "
        f"last_ok={status['last_success_utc']} clock={status['clock_offset_s']}"
    )


class Webhook:
    """Periodic + stall notifications to ``TSE_WEBHOOK_URL`` (if set)."""

    def __init__(self, url: str | None = None) -> None:
        self.url = url if url is not None else os.environ.get(WEBHOOK_ENV) or None
        self._last_post = float("-inf")
        self._stall_alerted = False

    async def maybe_post(self, status: dict[str, Any], *, seconds_since_success: float) -> None:
        if not self.url:
            return
        now = time.monotonic()
        line = summary_line(status)
        if seconds_since_success >= STALL_AFTER_S:
            if not self._stall_alerted:
                self._stall_alerted = True
                await self._post(f"STALL no successful TSE response for {seconds_since_success:.0f}s {line}")
        else:
            self._stall_alerted = False
        if now - self._last_post >= WEBHOOK_INTERVAL_S:
            self._last_post = now
            await self._post(line)

    async def _post(self, text: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(self.url, json={"text": text, "content": text})
        except Exception as exc:
            log.warning("Webhook POST failed: %s", exc)

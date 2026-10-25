"""Optional refresh of pleito/election codes from TSE ele-c.json."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from tse_scraper.config import ELE_C_URL, Settings

log = logging.getLogger(__name__)


def apply_ele_c_hints(settings: Settings, payload: dict[str, Any]) -> Settings:
    """
    If ele-c lists our target election under a pleito, adopt that pleito/cycle.
    CLI-explicit values already on settings are kept when they match ROUND_PRESETS;
    this only fills/corrects when the live config disagrees on pleito for the election id.
    """
    target_election = str(settings.election)
    for pl in payload.get("pl") or []:
        cycle = pl.get("c") or settings.cycle
        pleito_cd = pl.get("cd")
        for el in pl.get("e") or []:
            if str(el.get("cd")) == target_election or str(el.get("cdt2")) == target_election:
                # Prefer exact cd match; cdt2 means 2nd-round code lives on 1st-round entry
                if str(el.get("cd")) == target_election and pleito_cd:
                    settings.pleito = int(pleito_cd)
                    settings.cycle = str(cycle)
                    log.info(
                        "ele-c: election %s → pleito %s cycle %s",
                        target_election,
                        settings.pleito,
                        settings.cycle,
                    )
                    return settings
    # Second pass: 2nd-round election may appear only as cdt2 on 1st-round row
    # under a *different* pleito once TSE publishes 3221 — scan again for cdt2.
    for pl in payload.get("pl") or []:
        for el in pl.get("e") or []:
            if str(el.get("cdt2")) == target_election and pl.get("cd"):
                # Keep configured 2nd-round pleito if already 3221; only log hint
                log.info(
                    "ele-c: election %s listed as cdt2 under pleito %s "
                    "(using configured pleito %s)",
                    target_election,
                    pl.get("cd"),
                    settings.pleito,
                )
                return settings
    log.warning(
        "ele-c: election %s not found; keeping pleito=%s cycle=%s",
        target_election,
        settings.pleito,
        settings.cycle,
    )
    return settings


async def refresh_settings_from_ele_c(settings: Settings) -> Settings:
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(ELE_C_URL)
            resp.raise_for_status()
            payload = resp.json()
        return apply_ele_c_hints(settings, payload)
    except Exception as exc:
        log.warning("Could not refresh ele-c.json: %s", exc)
        return settings

"""TSE CDN URL builders for arquivo-urna (EA16 / EA18 / BU)."""

from __future__ import annotations

from tse_scraper.config import CDN_BASE, Settings


def _pleito_token(pleito: int) -> str:
    return f"p{pleito:06d}"


def arquivo_urna_base(settings: Settings) -> str:
    return (
        f"{CDN_BASE}/{settings.ambiente}/{settings.cycle}/"
        f"arquivo-urna/{settings.pleito}"
    )


def ea16_url(settings: Settings, uf: str) -> str:
    uf_l = uf.lower()
    name = f"{uf_l}-{_pleito_token(settings.pleito)}-cs.json"
    return f"{arquivo_urna_base(settings)}/config/{uf_l}/{name}"


def ea18_url(
    settings: Settings,
    uf: str,
    muni: str,
    zone: str,
    section: str,
) -> str:
    uf_l = uf.lower()
    m = str(muni).zfill(5)
    z = str(zone).zfill(4)
    s = str(section).zfill(4)
    name = (
        f"{_pleito_token(settings.pleito)}-{uf_l}-m{m}-z{z}-s{s}-aux.json"
    )
    return (
        f"{arquivo_urna_base(settings)}/dados/{uf_l}/{m}/{z}/{s}/{name}"
    )


def bu_url(
    settings: Settings,
    uf: str,
    muni: str,
    zone: str,
    section: str,
    file_hash: str,
    filename: str,
) -> str:
    uf_l = uf.lower()
    m = str(muni).zfill(5)
    z = str(zone).zfill(4)
    s = str(section).zfill(4)
    return (
        f"{arquivo_urna_base(settings)}/dados/{uf_l}/{m}/{z}/{s}/"
        f"{file_hash}/{filename}"
    )

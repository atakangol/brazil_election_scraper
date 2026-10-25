"""Parse presidential votes from TSE BU (ASN.1 BER)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from tse_scraper.models import PresidentialVotes

log = logging.getLogger(__name__)

_CONV = None


def _get_converter(asn1_path: Path):
    global _CONV
    if _CONV is None:
        import asn1tools

        if not asn1_path.is_file():
            raise FileNotFoundError(f"ASN.1 spec not found: {asn1_path}")
        _CONV = asn1tools.compile_files(str(asn1_path), codec="ber")
    return _CONV


def _cargo_is_president(codigo_cargo: Any) -> bool:
    if codigo_cargo is None:
        return False
    if isinstance(codigo_cargo, tuple) and len(codigo_cargo) == 2:
        kind, value = codigo_cargo
        if kind == "cargoConstitucional":
            return value in ("presidente", 1, "1")
        return False
    if isinstance(codigo_cargo, dict):
        if "cargoConstitucional" in codigo_cargo:
            return codigo_cargo["cargoConstitucional"] in ("presidente", 1)
    return False


def _as_tipo_voto(value: Any) -> str:
    if isinstance(value, str):
        return value
    return str(value)


def extract_presidential_votes(bu_decoded: dict[str, Any]) -> PresidentialVotes:
    """Walk resultadosVotacaoPorEleicao for cargo presidente."""
    result = PresidentialVotes()
    elections = bu_decoded.get("resultadosVotacaoPorEleicao") or []

    for eleicao in elections:
        result.total_registered = eleicao.get("qtdEleitoresAptos")
        result.election_id = eleicao.get("idEleicao")
        for rv in eleicao.get("resultadosVotacao") or []:
            for total in rv.get("totaisVotosCargo") or []:
                if not _cargo_is_president(total.get("codigoCargo")):
                    continue
                for voto in total.get("votosVotaveis") or []:
                    tipo = _as_tipo_voto(voto.get("tipoVoto"))
                    qtd = int(voto.get("quantidadeVotos") or 0)
                    if tipo in ("branco", "2"):
                        result.blank += qtd
                    elif tipo in ("nulo", "3"):
                        result.null += qtd
                    elif tipo in ("nominal", "1"):
                        ident = voto.get("identificacaoVotavel") or {}
                        code = ident.get("codigo")
                        if code is not None:
                            key = str(code)
                            result.candidates[key] = (
                                result.candidates.get(key, 0) + qtd
                            )
                    elif tipo in ("legenda", "4"):
                        ident = voto.get("identificacaoVotavel") or {}
                        partido = ident.get("partido")
                        key = f"legenda:{partido}"
                        result.candidates[key] = (
                            result.candidates.get(key, 0) + qtd
                        )
                result.raw_summary = {
                    "election_id": result.election_id,
                    "candidates": dict(result.candidates),
                    "blank": result.blank,
                    "null": result.null,
                    "total_registered": result.total_registered,
                }
                return result

    # Fallback: first majoritario cargo if president label not found
    for eleicao in elections:
        result.total_registered = eleicao.get("qtdEleitoresAptos")
        result.election_id = eleicao.get("idEleicao")
        for rv in eleicao.get("resultadosVotacao") or []:
            if str(rv.get("tipoCargo")) not in ("majoritario", "1"):
                continue
            for total in rv.get("totaisVotosCargo") or []:
                for voto in total.get("votosVotaveis") or []:
                    tipo = _as_tipo_voto(voto.get("tipoVoto"))
                    qtd = int(voto.get("quantidadeVotos") or 0)
                    if tipo in ("branco", "2"):
                        result.blank += qtd
                    elif tipo in ("nulo", "3"):
                        result.null += qtd
                    elif tipo in ("nominal", "1"):
                        ident = voto.get("identificacaoVotavel") or {}
                        code = ident.get("codigo")
                        if code is not None:
                            key = str(code)
                            result.candidates[key] = (
                                result.candidates.get(key, 0) + qtd
                            )
                result.raw_summary = {
                    "election_id": result.election_id,
                    "candidates": dict(result.candidates),
                    "blank": result.blank,
                    "null": result.null,
                    "total_registered": result.total_registered,
                    "fallback": "first_majoritario",
                }
                return result

    raise ValueError("No presidential / majoritario votes found in BU")


def parse_bu_bytes(data: bytes, asn1_path: Path) -> PresidentialVotes:
    conv = _get_converter(asn1_path)
    envelope = conv.decode("EntidadeEnvelopeGenerico", bytearray(data))
    bu_encoded = envelope["conteudo"]
    bu_decoded = conv.decode("EntidadeBoletimUrna", bu_encoded)
    return extract_presidential_votes(bu_decoded)

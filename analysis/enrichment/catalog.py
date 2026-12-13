"""Verified TSE and IBGE files for the enrichment tree.

URLs were checked on 12 Dec 2026 against the TSE open-data catalog and the
IBGE / geoftp directory listings (HTTP HEAD, or a directory listing for the
file name). Sizes in the storage doc are Content-Length values from that
check. This module only records locations; it does not download anything.

TSE text files are Latin-1, semicolon-separated, and quoted. 2026 coordinates
use a decimal comma. Join keys and the aggregated-section rule are documented
in ``docs/enrichment-storage.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

# Same order as tse_scraper.config.ALL_UFS, including ZZ (voters abroad).
UFS: tuple[str, ...] = (
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA",
    "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN",
    "RS", "RO", "RR", "SC", "SP", "SE", "TO", "ZZ",
)

# 2024 municipal section files are published for the 26 states. The TSE
# resultados-2024 catalog has no votacao_secao zip for DF or ZZ.
VOTACAO_2024_UFS: tuple[str, ...] = tuple(uf for uf in UFS if uf not in {"DF", "ZZ"})

TSE_ODSELE = "https://cdn.tse.jus.br/estatistica/sead/odsele"
TSE_BWEB_2026 = (
    "https://cdn.tse.jus.br/estatistica/sead/eleicoes/eleicoes2026/buweb"
)
# Every UF, including ZZ, shared these stamps on the TSE catalog (12 Dec 2026).
BWEB_2026_STAMP = {1: "051020261403", 2: "261020260742"}

IBGE_CENSO = "https://ftp.ibge.gov.br/Censos/Censo_Demografico_2022"
IBGE_SETOR = f"{IBGE_CENSO}/Agregados_por_Setores_Censitarios"
IBGE_RENDA = f"{IBGE_CENSO}/Agregados_por_Setores_Censitarios_Rendimento_do_Responsavel"
IBGE_FAVELAS = (
    f"{IBGE_CENSO}/Favelas_e_comunidades_urbanas_Resultados_do_universo/Anexos"
)
IBGE_PIB = "https://ftp.ibge.gov.br/Pib_Municipios/2022_2023/base"
IBGE_MALHA = (
    "https://geoftp.ibge.gov.br/organizacao_do_territorio/malhas_territoriais/"
    "malhas_de_setores_censitarios__divisoes_intramunicipais/censo_2022/setores/gpkg/BR"
)
IBGE_REGIOES = (
    "https://geoftp.ibge.gov.br/organizacao_do_territorio/divisao_regional/"
    "divisao_regional_do_brasil/divisao_regional_do_brasil_em_regioes_geograficas_2017/tabelas"
)
BOLSA_BASE = "https://portaldatransparencia.gov.br/download-de-dados/novo-bolsa-familia"

# CSV themes in Agregados_por_Setor_csv. Parentesco is published in the xlsx
# folder only (checked 12 Dec 2026); the municipal CSV folder does include it.
SETOR_CSV = (
    "Agregados_por_setores_alfabetizacao_BR.zip",
    "Agregados_por_setores_basico_BR_20260520.zip",
    "Agregados_por_setores_caracteristicas_domicilio1_BR_20261021.zip",
    "Agregados_por_setores_caracteristicas_domicilio2_BR_20250417.zip",
    "Agregados_por_setores_caracteristicas_domicilio3_BR_20250417.zip",
    "Agregados_por_setores_cor_ou_raca_BR.zip",
    "Agregados_por_setores_demografia_BR.zip",
    "Agregados_por_setores_domicilios_indigenas_BR.zip",
    "Agregados_por_setores_domicilios_quilombolas_BR.zip",
    "Agregados_por_setores_obitos_BR.zip",
    "Agregados_por_setores_pessoas_indigenas_BR.zip",
    "Agregados_por_setores_pessoas_quilombolas_BR.zip",
)
MUNICIPIO_CSV = (
    "Agregados_por_municipios_alfabetizacao_BR.zip",
    "Agregados_por_municipios_basico_BR_20260520.zip",
    "Agregados_por_municipios_caracteristicas_domicilio1_BR_20261021.zip",
    "Agregados_por_municipios_caracteristicas_domicilio2_BR_20250417.zip",
    "Agregados_por_municipios_caracteristicas_domicilio3_BR_20250417.zip",
    "Agregados_por_municipios_cor_ou_raca_BR.zip",
    "Agregados_por_municipios_demografia_BR.zip",
    "Agregados_por_municipios_domicilios_indigenas_BR.zip",
    "Agregados_por_municipios_domicilios_quilombolas_BR.zip",
    "Agregados_por_municipios_obitos_BR.zip",
    "Agregados_por_municipios_parentesco_BR.zip",
    "Agregados_por_municipios_pessoas_indigenas_BR.zip",
    "Agregados_por_municipios_pessoas_quilombolas_BR.zip",
)


@dataclass(frozen=True, slots=True)
class DatasetInfo:
    key: str
    tier: int
    provider: str
    title: str
    notes: str


@dataclass(frozen=True, slots=True)
class RemoteFile:
    file_id: str
    dataset: str
    tier: int
    provider: str
    url: str
    relpath: str


def bolsa_months() -> tuple[str, ...]:
    """YYYYMM values listed on the Transparency Portal page on 12 Dec 2026.

    The page listed every month from 2023-03 through 2026-10, with no gaps.
    """
    months: list[str] = []
    year, month = 2023, 3
    while (year, month) <= (2026, 10):
        months.append(f"{year:04d}{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return tuple(months)


def _rel(path: str) -> str:
    pure = PurePosixPath(path)
    if pure.is_absolute() or not path or ".." in pure.parts:
        raise ValueError(f"Unsafe enrichment path: {path}")
    return pure.as_posix()


def _file(
    *,
    file_id: str,
    dataset: DatasetInfo,
    url: str,
    relpath: str,
) -> RemoteFile:
    if not url.startswith("https://"):
        raise ValueError(f"Enrichment URL must be https: {url}")
    return RemoteFile(
        file_id=file_id,
        dataset=dataset.key,
        tier=dataset.tier,
        provider=dataset.provider,
        url=url,
        relpath=_rel(relpath),
    )


def _single_zip(dataset: DatasetInfo, url: str, filename: str, folder: str) -> RemoteFile:
    return _file(
        file_id=dataset.key,
        dataset=dataset,
        url=url,
        relpath=f"{folder}/{filename}",
    )


def build_catalog() -> tuple[tuple[DatasetInfo, ...], tuple[RemoteFile, ...]]:
    """Return datasets in tier order and every file that belongs to them."""
    datasets: list[DatasetInfo] = []
    files: list[RemoteFile] = []

    def add_dataset(info: DatasetInfo) -> DatasetInfo:
        datasets.append(info)
        return info

    t1 = "raw/tier1/tse"
    t2 = "raw/tier2/tse"

    local_2026 = add_dataset(DatasetInfo(
        "local_votacao_2026", 1, "TSE",
        "Polling places and coordinates, 2026",
        "One zip, one CSV per UF. Latin-1, semicolon-separated. "
        "2026 latitude and longitude use a decimal comma. -1 and 0 mean missing.",
    ))
    files.append(_single_zip(
        local_2026,
        f"{TSE_ODSELE}/eleitorado_locais_votacao/eleitorado_local_votacao_2026.zip",
        "eleitorado_local_votacao_2026.zip",
        f"{t1}/eleitorado_local_votacao",
    ))

    perfil_2026 = add_dataset(DatasetInfo(
        "perfil_eleitor_secao_2026", 1, "TSE",
        "Voter profile per section, 2026",
        "One zip per UF, including ZZ. Latin-1, semicolon-separated. "
        "Fold aggregated sections onto NR_SECAO_PRINCIPAL before joining to night.sqlite.",
    ))
    for uf in UFS:
        name = f"perfil_eleitor_secao_2026_{uf}.zip"
        files.append(_file(
            file_id=f"perfil_eleitor_secao_2026_{uf}",
            dataset=perfil_2026,
            url=f"{TSE_ODSELE}/perfil_eleitor_secao/{name}",
            relpath=f"{t1}/perfil_eleitor_secao/2026/{name}",
        ))

    votacao_2026 = add_dataset(DatasetInfo(
        "votacao_secao_2026", 1, "TSE",
        "Section results, 2026",
        "Official TSE section file for both rounds. Latin-1, semicolon-separated. "
        "Ballot numbers are NR_VOTAVEL. night.sqlite remains the vote table for this project.",
    ))
    files.append(_single_zip(
        votacao_2026,
        f"{TSE_ODSELE}/votacao_secao/votacao_secao_2026_BR.zip",
        "votacao_secao_2026_BR.zip",
        f"{t1}/votacao_secao",
    ))

    detalhe_2026 = add_dataset(DatasetInfo(
        "detalhe_votacao_secao_2026", 1, "TSE",
        "Section turnout detail, 2026",
        "QT_APTOS, attendance, abstention, blank and null, plus 2026 ballot-receipt fields. "
        "Latin-1, semicolon-separated.",
    ))
    files.append(_single_zip(
        detalhe_2026,
        f"{TSE_ODSELE}/detalhe_votacao_secao/detalhe_votacao_secao_2026.zip",
        "detalhe_votacao_secao_2026.zip",
        f"{t1}/detalhe_votacao_secao",
    ))

    bweb_2026 = add_dataset(DatasetInfo(
        "bweb_2026", 1, "TSE",
        "Boletim de urna CSV, 2026",
        "Both rounds, every UF including ZZ. Stamps 051020261403 (round 1) and "
        "261020260742 (round 2) from the TSE catalog. A .sha512 sidecar exists at the "
        "same URL with .sha512 appended; this downloader stores its own SHA-256.",
    ))
    for rnd, stamp in BWEB_2026_STAMP.items():
        for uf in UFS:
            name = f"bweb_{rnd}t_{uf}_{stamp}.zip"
            files.append(_file(
                file_id=f"bweb_2026_{rnd}t_{uf}",
                dataset=bweb_2026,
                url=f"{TSE_BWEB_2026}/{name}",
                relpath=f"{t1}/bweb/2026/{name}",
            ))

    votacao_2022 = add_dataset(DatasetInfo(
        "votacao_secao_2022", 2, "TSE",
        "Section results, 2022",
        "Presidential section results, both rounds. Latin-1, semicolon-separated.",
    ))
    files.append(_single_zip(
        votacao_2022,
        f"{TSE_ODSELE}/votacao_secao/votacao_secao_2022_BR.zip",
        "votacao_secao_2022_BR.zip",
        f"{t2}/votacao_secao",
    ))

    votacao_2018 = add_dataset(DatasetInfo(
        "votacao_secao_2018", 2, "TSE",
        "Section results, 2018",
        "First presidential election after the 2017 rezoning. Latin-1, semicolon-separated.",
    ))
    files.append(_single_zip(
        votacao_2018,
        f"{TSE_ODSELE}/votacao_secao/votacao_secao_2018_BR.zip",
        "votacao_secao_2018_BR.zip",
        f"{t2}/votacao_secao",
    ))

    votacao_2024 = add_dataset(DatasetInfo(
        "votacao_secao_2024", 2, "TSE",
        "Municipal section results, 2024",
        "One zip per state. DF and ZZ are not in the TSE 2024 section-file list. "
        "Mayor and councillor votes, a local baseline. Latin-1, semicolon-separated.",
    ))
    for uf in VOTACAO_2024_UFS:
        name = f"votacao_secao_2024_{uf}.zip"
        files.append(_file(
            file_id=f"votacao_secao_2024_{uf}",
            dataset=votacao_2024,
            url=f"{TSE_ODSELE}/votacao_secao/{name}",
            relpath=f"{t2}/votacao_secao/2024/{name}",
        ))

    local_2022 = add_dataset(DatasetInfo(
        "local_votacao_2022", 2, "TSE",
        "Polling places and coordinates, 2022",
        "Latin-1, semicolon-separated. 2022 coordinates use a decimal point.",
    ))
    files.append(_single_zip(
        local_2022,
        f"{TSE_ODSELE}/eleitorado_locais_votacao/eleitorado_local_votacao_2022.zip",
        "eleitorado_local_votacao_2022.zip",
        f"{t2}/eleitorado_local_votacao",
    ))

    local_2018 = add_dataset(DatasetInfo(
        "local_votacao_2018", 2, "TSE",
        "Polling places and coordinates, 2018",
        "Latin-1, semicolon-separated.",
    ))
    files.append(_single_zip(
        local_2018,
        f"{TSE_ODSELE}/eleitorado_locais_votacao/eleitorado_local_votacao_2018.zip",
        "eleitorado_local_votacao_2018.zip",
        f"{t2}/eleitorado_local_votacao",
    ))

    perfil_2022 = add_dataset(DatasetInfo(
        "perfil_eleitor_secao_2022", 2, "TSE",
        "Voter profile per section, 2022",
        "One zip per UF, including ZZ. Latin-1, semicolon-separated. "
        "2022 count columns are named QT_ELEITORES_PERFIL and QT_ELEITORES_INC_NM_SOCIAL.",
    ))
    for uf in UFS:
        name = f"perfil_eleitor_secao_2022_{uf}.zip"
        files.append(_file(
            file_id=f"perfil_eleitor_secao_2022_{uf}",
            dataset=perfil_2022,
            url=f"{TSE_ODSELE}/perfil_eleitor_secao/{name}",
            relpath=f"{t2}/perfil_eleitor_secao/2022/{name}",
        ))

    detalhe_2022 = add_dataset(DatasetInfo(
        "detalhe_votacao_secao_2022", 2, "TSE",
        "Section turnout detail, 2022",
        "Attendance, abstention, blank and null per section and office. "
        "Latin-1, semicolon-separated.",
    ))
    files.append(_single_zip(
        detalhe_2022,
        f"{TSE_ODSELE}/detalhe_votacao_secao/detalhe_votacao_secao_2022.zip",
        "detalhe_votacao_secao_2022.zip",
        f"{t2}/detalhe_votacao_secao",
    ))

    crosswalk = add_dataset(DatasetInfo(
        "municipio_tse_ibge", 3, "TSE",
        "TSE to IBGE municipality crosswalk",
        "CD_MUNICIPIO_TSE (5 digits) to CD_MUNICIPIO_IBGE (7 digits). "
        "ZZ has no IBGE code. Regenerated by TSE on 6 Dec 2026.",
    ))
    files.append(_single_zip(
        crosswalk,
        f"{TSE_ODSELE}/municipio_tse_ibge/municipio_tse_ibge.zip",
        "municipio_tse_ibge.zip",
        "raw/tier3/tse/municipio_tse_ibge",
    ))

    setores = add_dataset(DatasetInfo(
        "ibge_setores_2022", 3, "IBGE",
        "Census 2022 tract tables",
        "CSV zips from Agregados_por_Setor_csv, the tract data dictionary, and the "
        "parentesco zip from Agregados_por_Setor_xlsx (no parentesco CSV was listed).",
    ))
    for name in SETOR_CSV:
        files.append(_file(
            file_id=f"ibge_setores_2022_{name}",
            dataset=setores,
            url=f"{IBGE_SETOR}/Agregados_por_Setor_csv/{name}",
            relpath=f"raw/tier3/ibge/setores/{name}",
        ))
    files.append(_file(
        file_id="ibge_setores_2022_parentesco",
        dataset=setores,
        url=f"{IBGE_SETOR}/Agregados_por_Setor_xlsx/Agregados_por_setores_parentesco_BR.zip",
        relpath="raw/tier3/ibge/setores/Agregados_por_setores_parentesco_BR.zip",
    ))
    dict_name = "dicionario_de_dados_agregados_por_setores_censitarios_20261113.xlsx"
    files.append(_file(
        file_id="ibge_setores_2022_dicionario",
        dataset=setores,
        url=f"{IBGE_SETOR}/{dict_name}",
        relpath=f"raw/tier3/ibge/setores/{dict_name}",
    ))

    renda = add_dataset(DatasetInfo(
        "ibge_renda_2022", 3, "IBGE",
        "Census 2022 household-head income",
        "Tract and municipality CSV zips plus the data dictionary. "
        "V06004 is the mean and V06006 the median; tracts with fewer than 5 households are suppressed.",
    ))
    for name, folder in (
        ("Agregados_por_setores_renda_responsavel_BR_20260508_csv.zip", "setores"),
        ("Agregados_por_municipios_renda_responsavel_BR_20260508_csv.zip", "municipios"),
        ("dicionario_de_dados_renda_responsavel_20260508.xlsx", "setores"),
    ):
        files.append(_file(
            file_id=f"ibge_renda_2022_{name}",
            dataset=renda,
            url=f"{IBGE_RENDA}/{name}",
            relpath=f"raw/tier3/ibge/renda/{folder}/{name}",
        ))

    malha = add_dataset(DatasetInfo(
        "ibge_setores_malha_2022", 3, "IBGE",
        "Census 2022 tract polygons",
        "BR_setores_CD2022.gpkg, the national census-tract mesh.",
    ))
    files.append(_single_zip(
        malha,
        f"{IBGE_MALHA}/BR_setores_CD2022.gpkg",
        "BR_setores_CD2022.gpkg",
        "raw/tier3/ibge/malha",
    ))

    favelas = add_dataset(DatasetInfo(
        "ibge_favelas_setores_2022", 3, "IBGE",
        "Favelas and urban communities by tract, 2022",
        "XLSX annex. An ODS twin of the same table is on the same folder and is not downloaded.",
    ))
    fav_name = "FavelaseComunidadesUrbanas2022Setores_20250417.xlsx"
    files.append(_single_zip(
        favelas,
        f"{IBGE_FAVELAS}/{fav_name}",
        fav_name,
        "raw/tier3/ibge/favelas",
    ))

    municipios = add_dataset(DatasetInfo(
        "ibge_municipios_2022", 3, "IBGE",
        "Census 2022 municipal tables",
        "Same themes as the tract CSVs, including parentesco, for a municipality fallback. "
        "Join through the TSE-IBGE crosswalk.",
    ))
    for name in MUNICIPIO_CSV:
        files.append(_file(
            file_id=f"ibge_municipios_2022_{name}",
            dataset=municipios,
            url=f"{IBGE_SETOR}/Agregados_por_Municipio_csv/{name}",
            relpath=f"raw/tier3/ibge/municipios/{name}",
        ))

    pib = add_dataset(DatasetInfo(
        "ibge_pib_municipios", 3, "IBGE",
        "Municipal GDP, 2002-2023",
        "XLSX bases for 2002-2009 and 2010-2023 from the 2022-2023 release. "
        "ODS and TXT twins are not downloaded.",
    ))
    for name in ("base_de_dados_2002_2009_xlsx.zip", "base_de_dados_2010_2023_xlsx.zip"):
        files.append(_file(
            file_id=f"ibge_pib_municipios_{name}",
            dataset=pib,
            url=f"{IBGE_PIB}/{name}",
            relpath=f"raw/tier3/ibge/pib/{name}",
        ))

    regioes = add_dataset(DatasetInfo(
        "ibge_regioes_2017", 3, "IBGE",
        "Geographic regions, 2017",
        "Municipality composition of immediate and intermediate regions. XLSX. "
        "ODS and XLS twins are not downloaded.",
    ))
    reg_name = "regioes_geograficas_composicao_por_municipios_2017_20180911.xlsx"
    files.append(_single_zip(
        regioes,
        f"{IBGE_REGIOES}/{reg_name}",
        reg_name,
        "raw/tier3/ibge/regioes",
    ))

    bolsa = add_dataset(DatasetInfo(
        "bolsa_familia", 3, "MDS",
        "Bolsa Familia monthly extracts",
        "Transparency Portal zips, one per month from 2023-03 through 2026-10. "
        "Each zip holds a CSV named YYYYMM_NovoBolsaFamilia.csv. "
        "About 330-370 MB per month.",
    ))
    for ym in bolsa_months():
        files.append(_file(
            file_id=f"bolsa_familia_{ym}",
            dataset=bolsa,
            url=f"{BOLSA_BASE}/{ym}",
            relpath=f"raw/tier3/mds/bolsa_familia/{ym}_NovoBolsaFamilia.zip",
        ))

    return tuple(datasets), tuple(files)


_DATASETS, _FILES = build_catalog()


def datasets() -> tuple[DatasetInfo, ...]:
    return _DATASETS


def all_files() -> tuple[RemoteFile, ...]:
    return _FILES


def dataset_by_key() -> dict[str, DatasetInfo]:
    return {item.key: item for item in _DATASETS}


def select_files(
    *,
    tiers: set[int] | None = None,
    datasets_or_files: set[str] | None = None,
) -> tuple[RemoteFile, ...]:
    """Filter the catalog. An unknown key raises ``KeyError``.

    A selector matches a dataset key or a single ``file_id``. With both
    ``tiers`` and selectors set, a file has to match both.
    """
    known_datasets = {item.key for item in _DATASETS}
    known_ids = {item.file_id for item in _FILES}
    if datasets_or_files:
        unknown = sorted(datasets_or_files - known_datasets - known_ids)
        if unknown:
            raise KeyError(", ".join(unknown))
    chosen: list[RemoteFile] = []
    for item in _FILES:
        if tiers is not None and item.tier not in tiers:
            continue
        if datasets_or_files is not None and (
            item.dataset not in datasets_or_files and item.file_id not in datasets_or_files
        ):
            continue
        chosen.append(item)
    return tuple(chosen)

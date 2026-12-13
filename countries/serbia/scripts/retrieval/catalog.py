"""Verified Serbian election, census and boundary files for the retrieval tree.

Every URL was checked on 12-13 Dec 2026 (TRT) with HTTP HEAD, or a 1-byte
Range GET when HEAD gave no length; the evidence (status, Content-Length,
ETag, Last-Modified, content type) is in verified_urls.json beside this
module. This module only records locations; it does not download anything.

Tiers
  1  core ballot-box results for the modelling rounds + arrival-proxy documents
     (2022 presidential 42732, 2023 parliamentary 341140, Oct 2026 parliamentary
     680072), archived by javni-uvid/izborna-analiza (izbornipodaci.rs) at a
     pinned commit, plus RIK's own 2022 station table (XLS)
  2  extended ballot-box history: SAGE 2012-2022 national rounds, 2023 Vojvodina
     provincial, 2024 Belgrade local, every archived version of the 2026 file
  3  enrichment: RZS 2022 census tables, RZS open-data codebooks (sifra_opstine,
     settlements), municipal wages / employment / population estimates, RZS
     "Municipalities and regions 2025", municipality boundaries (GADM 4.1,
     geoBoundaries, HDX COD-AB, izborna-analiza OSM-derived geometry)

Encoding notes: RIK/archiver CSVs are UTF-8 with BOM, comma-separated.
RZS open-data CSVs are UTF-8 with BOM and CRLF, Cyrillic, long format
(idindikator, mes, god, IDTer, nTer, vrednost, ...); IDTer / MBOPS equal RIK's
sifra_opstine (incl. 33000 abroad, 55001 prisons). The RZS open-data server
answers the bare curl user agent with an HTML 403 page under HTTP 200, so the
downloader checks every file's leading bytes against its expected format.
"""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

IZB_REPO = "https://github.com/javni-uvid/izborna-analiza"
IZB_SHA = "60eef4cadca31dc52c5aedf61f38af03636bcf55"  # archiver state 2026-12-12T07:43Z
IZB_RAW = f"https://raw.githubusercontent.com/javni-uvid/izborna-analiza/{IZB_SHA}"

ROUND_FILES: dict[str, tuple[str, ...]] = {
    "42732": ("results.csv", "meta.json", "documents.json", "settlements.json", "commission.json",
              "first_seen.json", "flags_seen.json", "snapshots.jsonl", "station_lists.json"),
    "341140": ("results.csv", "meta.json", "documents.json", "settlements.json", "commission.json", "boards.json",
               "first_seen.json", "flags_seen.json", "snapshots.jsonl", "station_lists.json"),
    "680072": ("results.csv", "meta.json", "documents.json", "settlements.json", "commission.json", "boards.json",
               "changes.jsonl", "observers.json", "observer_reviews.csv", "state.json", "first_seen.json",
               "flags_seen.json", "snapshots.jsonl", "station_lists.json"),
    "341143": ("results.csv", "meta.json", "documents.json", "settlements.json", "commission.json", "boards.json",
               "first_seen.json", "flags_seen.json", "snapshots.jsonl"),
    "567956": ("results.csv", "meta.json", "documents.json", "settlements.json", "commission.json", "boards.json",
               "first_seen.json", "flags_seen.json", "snapshots.jsonl"),
}

# Every git version of data/rounds/680072/results.csv in the archiver (1-6 Nov 2026).
HISTORY_680072: tuple[tuple[str, str], ...] = (
    ("v1", "73c57c81cfd52bcf3732ac4f21334fa8cc451aeb"),
    ("v2", "0011cfaf4be09ba02c4ce0f107d4bdb9b489b3eb"),
    ("v3", "b9df4ef494c36adf6a4d5d1c313533ccc41443bb"),
    ("v4", "d6ef7c902c7dfab632fa7457924dceb1d8e91ffd"),
    ("v5", "b882b28ad7487be1969be179eb1bd7f0e2b057b5"),
    ("v6", "532a60e2094e7f5d69ba502993601f35ba649547"),
    ("v7", "43ee094f641ea7f12802bf9a030c05826d9d4397"),
)

RIK_2022_XLS = (
    "https://www.rik.parlament.gov.rs/extfile/sr/files/additionalDocuments/317/350/"
    "Tabela_3_po_birackim_mestima_predsednik_17_04_2022_01h16.XLS"
)
SAGE_CSV = "https://storage.googleapis.com/sage-archive/csv/Serbia/SAGE_Serbia_{year}_csv.zip"
SAGE_YEARS: tuple[int, ...] = (2022, 2020, 2017, 2016, 2014, 2012)

POPIS = "https://popis2022.stat.gov.rs/media"
CENSUS_MUNICIPALITIES: tuple[tuple[str, str], ...] = (
    ("31359/0_ukupan-broj-stanovnika.xlsx", "total population"),
    ("31360/1_stanovnistvo-prema-nacionalnoj-pripadnosti-i-polu.xlsx", "ethnicity by sex"),
    ("31361/2_stanovnistvo-prema-starosti-i-polu.xlsx", "age by sex"),
    ("31362/3_stanovnistvo-staro-15-i-vise-godina-prema-skolskoj-spremi-i-polu.xlsx", "education (15+) by sex"),
    ("31364/5_stanovnistvo-staro-15-i-vise-godina-prema-kompjuterskoj-pismenosti-i-polu.xlsx", "computer literacy"),
    ("31372/13_stanovnistvo-prema-migratornim-obelezjima.xlsx", "migration characteristics"),
    ("31414/17_stanovnistvo-prema-ekonomskoj-aktivnosti-starosti-i-polu.xlsx", "economic activity by age and sex"),
    ("31417/20_stanovnistvo-staro-15-i-vise-godina-prema-skolskoj-spremi-polu-starosti-i-tipu-naselja.xlsx",
     "education by sex, age and settlement type (urban/other)"),
)
CENSUS_SETTLEMENTS: tuple[tuple[str, str], ...] = (
    ("31355/0_ukupan-broj-stanovnika-naselja.xlsx", "total population"),
    ("31356/1_stanovnistvo-prema-starosti-i-polu.xlsx", "age by sex"),
    ("31357/2_domacinstva-prema-broju-clanova.xlsx", "households by size"),
    ("31358/3_porodice-prema-tipu-i-broju-clanova.xlsx", "families by type and size"),
    ("31418/4_uporedni-pregled-broja-stanovnika-1948-2022.xlsx", "population at every census 1948-2022"),
    ("31419/5_uporedni-pregled-broja-domacinstava-1948-2022.xlsx", "households at every census 1948-2022"),
    ("31429/t1i.xlsx", "dwellings: number and floor space"),
)
RZS_OPENDATA = "https://opendata.stat.gov.rs/data/WcfJsonRestService.Service1.svc/dataset/{code}/1/csv"
RZS_PUB_2025 = "https://publikacije.stat.gov.rs/G2025"
GB_SNAPSHOT = (
    "https://www.geoboundaries.org/data/snapshots/"
    "1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc/gbOpen/SRB"
)
HDX_COD_AB = "https://data.humdata.org/dataset/0140f323-5574-4240-ba3e-a35f92ff6c97/resource"


@dataclass(frozen=True)
class DatasetInfo:
    key: str
    tier: int
    provider: str
    title: str
    notes: str


@dataclass(frozen=True)
class RemoteFile:
    file_id: str
    dataset: str
    tier: int
    provider: str
    url: str
    relpath: str
    expect: str  # leading-bytes check: csv, json, zip, ole, pdf, gpkg


_EXPECT_BY_SUFFIX = {
    ".csv": "csv", ".json": "json", ".jsonl": "json", ".geojson": "json", ".xlsx": "zip", ".zip": "zip",
    ".xls": "ole", ".pdf": "pdf", ".gpkg": "gpkg",
}


def _rel(path: str) -> str:
    pure = PurePosixPath(path)
    if pure.is_absolute() or not path or ".." in pure.parts:
        raise ValueError(f"Unsafe path: {path}")
    return pure.as_posix()


def _expect_for(name: str) -> str:
    return _EXPECT_BY_SUFFIX.get(PurePosixPath(name).suffix.lower(), "any")


def build_catalog() -> tuple[tuple[DatasetInfo, ...], tuple[RemoteFile, ...]]:
    datasets: list[DatasetInfo] = []
    files: list[RemoteFile] = []

    def add_dataset(info: DatasetInfo) -> DatasetInfo:
        datasets.append(info)
        return info

    def add(ds: DatasetInfo, url: str, relpath: str, *, name: str | None = None, expect: str | None = None) -> None:
        if not url.startswith("https://"):
            raise ValueError(f"URL must be https: {url}")
        rel = _rel(relpath)
        files.append(RemoteFile(
            file_id=f"{ds.key}/{name or PurePosixPath(rel).name}",
            dataset=ds.key, tier=ds.tier, provider=ds.provider, url=url, relpath=rel,
            expect=expect or _expect_for(rel),
        ))

    def add_round(ds: DatasetInfo, round_id: str, tier_dir: str) -> None:
        for fn in ROUND_FILES[round_id]:
            add(ds, f"{IZB_RAW}/data/rounds/{round_id}/{fn}", f"{tier_dir}/izborna-analiza/rounds/{round_id}/{fn}")

    # ---------------- tier 1 ----------------
    t1 = "raw/tier1"
    add_round(add_dataset(DatasetInfo(
        "izborna_2022_presidential_r1", 1, "izborna-analiza",
        "2022 presidential round 1 (RIK 42732), 8,267 stations",
        "RIK station CSV (8 candidates) + RG-2 minutes upload times in documents.json (arrival proxy); "
        "vreme_unosa_rezultata is blank in this round")), "42732", t1)
    add_round(add_dataset(DatasetInfo(
        "izborna_2023_parliamentary", 1, "izborna-analiza",
        "2023 parliamentary (RIK 341140), 8,273 stations",
        "18 lists; vreme_unosa_rezultata intact (983 distinct minutes) and equal to the RG-2 upload "
        "minute at 8,151 stations")), "341140", t1)
    add_round(add_dataset(DatasetInfo(
        "izborna_2026_parliamentary", 1, "izborna-analiza",
        "Oct 2026 parliamentary (RIK 680072), 8,392 stations",
        "byte-identical to RIK's CSV export; vreme_unosa_rezultata batch-overwritten (2026-11-05 12:45), "
        "use documents.json RG-2 upload times as arrival proxy")), "680072", t1)
    ds = add_dataset(DatasetInfo(
        "rik_2022_presidential_xls", 1, "rik",
        "RIK official 2022 presidential table by polling station (XLS)",
        "source of the archiver's 42732 table; verified cell-by-cell (0 differences)"))
    add(ds, RIK_2022_XLS, f"{t1}/rik/42732/Tabela_3_po_birackim_mestima_predsednik_17_04_2022_01h16.XLS")
    ds = add_dataset(DatasetInfo(
        "izborna_reference", 1, "izborna-analiza",
        "Archiver reference tables", "round list, hand-placed station settlements, station-list fixes"))
    for fn in ("data/rounds.json", "data/settlements.csv", "data/station_lists.csv", "data/places.csv"):
        add(ds, f"{IZB_RAW}/{fn}", f"{t1}/izborna-analiza/{fn.removeprefix('data/')}")

    # ---------------- tier 2 ----------------
    t2 = "raw/tier2"
    for year in SAGE_YEARS:
        contests = {
            2022: "2022 parliamentary + presidential + Jan 2022 referendum",
            2020: "2020 parliamentary", 2017: "2017 presidential", 2016: "2016 parliamentary",
            2014: "2014 parliamentary", 2012: "2012 parliamentary + presidential R1/R2",
        }[year]
        ds = add_dataset(DatasetInfo(
            f"sage_serbia_{year}", 2, "sage",
            f"SAGE Serbia {year} ballot-box returns ({contests})",
            "SAGE Small-Area Global Elections (Dasanaike 2026), CC BY 4.0; long format, one row per "
            "contestant x station; zip holds the CSV + README"))
        add(ds, SAGE_CSV.format(year=year), f"{t2}/sage/SAGE_Serbia_{year}_csv.zip")
    add_round(add_dataset(DatasetInfo(
        "izborna_2023_provincial_vojvodina", 2, "izborna-analiza",
        "2023 Vojvodina provincial (RIK 341143), 1,776 stations", "13 lists")), "341143", t2)
    add_round(add_dataset(DatasetInfo(
        "izborna_2024_local_belgrade", 2, "izborna-analiza",
        "2024 Belgrade city assembly (RIK 567956), 1,265 stations", "14 lists")), "567956", t2)
    ds = add_dataset(DatasetInfo(
        "izborna_2026_parliamentary_history", 2, "izborna-analiza",
        "Every archived version of the Oct 2026 results file (7 commits, 1-6 Nov 2026)",
        "shows the late repeated-vote stations and the batch rewrite of vreme_unosa_rezultata; "
        "no election-night snapshots exist"))
    for tag, sha in HISTORY_680072:
        add(ds, f"https://raw.githubusercontent.com/javni-uvid/izborna-analiza/{sha}/data/rounds/680072/results.csv",
            f"{t2}/izborna-analiza/history/680072/{tag}_{sha[:7]}_results.csv")

    # ---------------- tier 3 ----------------
    t3 = "raw/tier3"
    ds = add_dataset(DatasetInfo(
        "rzs_census2022_municipalities", 3, "rzs",
        "2022 Census tables by municipality/city (RZS popis2022)",
        "population, ethnicity, age/sex, education, computer literacy, migration, economic activity, "
        "urban/other settlement type; XLSX, Cyrillic headers"))
    for path, _ in CENSUS_MUNICIPALITIES:
        add(ds, f"{POPIS}/{path}", f"{t3}/rzs/popis2022/municipalities/{path.split('/', 1)[1]}")
    ds = add_dataset(DatasetInfo(
        "rzs_census2022_settlements", 3, "rzs",
        "2022 Census tables by settlement (naselje)",
        "population, age/sex, households, families, 1948-2022 history, dwellings; joins stations via the "
        "archiver's settlements.json"))
    for path, _ in CENSUS_SETTLEMENTS:
        add(ds, f"{POPIS}/{path}", f"{t3}/rzs/popis2022/settlements/{path.split('/', 1)[1]}")
    ds = add_dataset(DatasetInfo(
        "rzs_codebooks", 3, "rzs-opendata",
        "RZS codebooks: municipalities (SIFOPS) and settlements (SIFNAS)",
        "SIFOPS: MBOPS = RIK sifra_opstine (206 rows incl. 33000 abroad, 55001 prisons) + NUTS (IDNSTJ); "
        "SIFNAS: MBNAS settlement code -> MBOPS (6,170 settlements)"))
    add(ds, RZS_OPENDATA.format(code="SIFOPS"), f"{t3}/rzs/opendata/SIFOPS.csv", name="SIFOPS.csv")
    add(ds, RZS_OPENDATA.format(code="SIFNAS"), f"{t3}/rzs/opendata/SIFNAS.csv", name="SIFNAS.csv")
    ds = add_dataset(DatasetInfo(
        "rzs_municipal_indicators", 3, "rzs-opendata",
        "Municipal socioeconomic indicators (RZS open data, long CSV)",
        "2403040109IND02 average gross wage by municipality of residence, monthly 2018-2026; "
        "240204IND01 registered employment by municipality of work, 2015-2025; "
        "180304IND02 population estimates by municipality, 1961-2025"))
    for code in ("2403040109IND02", "240204IND01", "180304IND02"):
        add(ds, RZS_OPENDATA.format(code=code), f"{t3}/rzs/opendata/{code}.csv", name=f"{code}.csv")
    ds = add_dataset(DatasetInfo(
        "rzs_municipalities_regions_2025", 3, "rzs",
        "RZS 'Opštine i regioni u Republici Srbiji, 2025' (municipal yearbook)",
        "XLSX tables (wages, employment, unemployment, vital stats, education, economy per municipality) "
        "+ the 27 MB PDF"))
    add(ds, f"{RZS_PUB_2025}/Xls/G202513052.xlsx", f"{t3}/rzs/publikacije/G202513052.xlsx")
    add(ds, f"{RZS_PUB_2025}/Pdf/G202513052.pdf", f"{t3}/rzs/publikacije/G202513052.pdf")
    ds = add_dataset(DatasetInfo(
        "gadm41_srb", 3, "gadm", "GADM 4.1 Serbia GeoPackage (ADM0-2)",
        "ADM2 = municipalities/cities; GADM licence: free for academic use, no redistribution"))
    add(ds, "https://geodata.ucdavis.edu/gadm/gadm4.1/gpkg/gadm41_SRB.gpkg", f"{t3}/geo/gadm/gadm41_SRB.gpkg")
    ds = add_dataset(DatasetInfo(
        "geoboundaries_srb", 3, "geoboundaries", "geoBoundaries gbOpen SRB ADM1/ADM2 (snapshot 2 Nov 2026)",
        "source OpenStreetMap/Wambacher, ODbL 1.0; full and simplified GeoJSON"))
    for level in ("ADM1", "ADM2"):
        for suffix in ("", "_simplified"):
            fn = f"geoBoundaries-SRB-{level}{suffix}.geojson"
            add(ds, f"{GB_SNAPSHOT}/{level}/{fn}", f"{t3}/geo/geoboundaries/{fn}")
    ds = add_dataset(DatasetInfo(
        "hdx_cod_ab_srb", 3, "hdx", "OCHA COD-AB Serbia boundaries (HDX, 2019, ADM0-2)",
        "CC BY-IGO; 25 districts + Belgrade (ADM1), municipalities (ADM2) with P-codes; xlsx = gazetteer"))
    add(ds, f"{HDX_COD_AB}/1d6253dc-08f3-4633-9211-2d9d402b20d5/download/srb_admin_boundaries.geojson.zip",
        f"{t3}/geo/hdx/srb_admin_boundaries.geojson.zip")
    add(ds, f"{HDX_COD_AB}/c21839f4-386c-4cc1-bb4b-e12ff9c0b662/download/srb_admin_boundaries.shp.zip",
        f"{t3}/geo/hdx/srb_admin_boundaries.shp.zip")
    add(ds, f"{HDX_COD_AB}/4ddf6b18-a70a-459d-9881-f59dd4a35049/download/srb_admin_boundaries.xlsx",
        f"{t3}/geo/hdx/srb_admin_boundaries.xlsx")
    ds = add_dataset(DatasetInfo(
        "izborna_geo", 3, "izborna-analiza",
        "Archiver geometry keyed to RIK codes: municipalities, settlements (census-matched), Novi Sad quarters",
        "OpenStreetMap-derived, ODbL 1.0 (Kosovo municipalities: GESIS doi:10.7802/2358, CC BY 4.0)"))
    for fn in ("municipalities.json", "settlements.json", "quarters.json", "quarter_addresses.csv"):
        add(ds, f"{IZB_RAW}/data/geo/{fn}", f"{t3}/izborna-analiza/geo/{fn}")

    keys = [d.key for d in datasets]
    ids = [f.file_id for f in files]
    if len(set(keys)) != len(keys) or len(set(ids)) != len(ids):
        raise ValueError("duplicate dataset key or file id")
    if len({f.relpath.lower() for f in files}) != len(files):
        raise ValueError("duplicate destination path")
    return tuple(datasets), tuple(files)


_DATASETS, _FILES = build_catalog()


def datasets() -> tuple[DatasetInfo, ...]:
    return _DATASETS


def all_files() -> tuple[RemoteFile, ...]:
    return _FILES


def dataset_by_key() -> dict[str, DatasetInfo]:
    return {item.key: item for item in _DATASETS}


def shard_of_file(file_id: str, n: int) -> int:
    """crc32(file_id) % n, the same rule the live scraper uses for stations."""
    if n < 1:
        raise ValueError("n must be >= 1")
    return zlib.crc32(file_id.encode("utf-8")) % n


def select_files(
    *,
    tiers: set[int] | None = None,
    datasets_or_files: set[str] | None = None,
    shard: tuple[set[int], int] | None = None,
) -> tuple[RemoteFile, ...]:
    """Filter the catalog. An unknown selector raises KeyError.

    A selector matches a dataset key or a single file_id. Tier, selector and
    shard filters combine with AND. Shards partition whatever the other filters
    selected: for N workers, shards 0..N-1 together cover it exactly once.
    """
    known = {d.key for d in _DATASETS} | {f.file_id for f in _FILES}
    if datasets_or_files:
        unknown = sorted(datasets_or_files - known)
        if unknown:
            raise KeyError(", ".join(unknown))
    chosen: list[RemoteFile] = []
    for item in _FILES:
        if tiers is not None and item.tier not in tiers:
            continue
        if datasets_or_files is not None and item.dataset not in datasets_or_files and item.file_id not in datasets_or_files:
            continue
        if shard is not None and shard_of_file(item.file_id, shard[1]) not in shard[0]:
            continue
        chosen.append(item)
    return tuple(chosen)


@lru_cache(maxsize=1)
def verified_urls() -> dict:
    """URL -> verification record (status, bytes, etag, last_modified, content_type, checked_utc)."""
    path = Path(__file__).with_name("verified_urls.json")
    return json.loads(path.read_text(encoding="utf-8"))["urls"]


def approx_bytes(spec: RemoteFile) -> int | None:
    rec = verified_urls().get(spec.url) or {}
    return rec.get("bytes") or rec.get("bytes_measured_get")

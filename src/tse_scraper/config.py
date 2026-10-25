"""Runtime settings for 1st / 2nd round TSE collection."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from tse_scraper.sharding import ShardFilter

# Brazilian UFs + overseas (ZZ)
ALL_UFS: tuple[str, ...] = (
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA",
    "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN",
    "RS", "RO", "RR", "SC", "SP", "SE", "TO", "ZZ",
)

# Round presets (overrideable; ele-c.json can refine at startup)
ROUND_PRESETS: dict[int, dict[str, str | int]] = {
    1: {
        "cycle": "ele2026",
        "pleito": 3220,
        "election": 6257,
        "cargo": 1,
    },
    2: {
        "cycle": "ele2026",
        "pleito": 3221,
        "election": 6258,
        "cargo": 1,
    },
}

ELE_C_URL = "https://resultados.tse.jus.br/oficial/comum/config/ele-c.json"
CDN_BASE = "https://resultados.tse.jus.br"


@dataclass
class Settings:
    """Collector configuration. Default = 2nd round 2026."""

    round: int = 2
    cycle: str = "ele2026"
    ambiente: str = "oficial"
    pleito: int = 3221
    election: int = 6258
    cargo: int = 1

    max_rps: float = 60.0
    hard_cap_rps: float = 98.0
    ea16_interval_s: float = 60.0
    workers: int = 32
    ufs: tuple[str, ...] = ALL_UFS

    data_dir: Path = field(default_factory=lambda: Path("data"))
    user_agent: str = "tse-scraper/0.1 (+research; respectful rate limit)"

    shard_ids: frozenset[int] = frozenset({0})
    n_shards: int = 1
    node_id: str = "local"
    throttle_on_403: bool = True
    sample_outside: bool = True

    @property
    def shard_filter(self) -> ShardFilter:
        return ShardFilter(ids=self.shard_ids, n=self.n_shards)

    @property
    def spare_sampling(self) -> bool:
        """Fill unused rate with random ballots this node does not own."""
        return self.sample_outside and len(self.shard_ids) < self.n_shards

    @property
    def db_path(self) -> Path:
        return self.data_dir / "archive.sqlite3"

    @property
    def status_dir(self) -> Path:
        return self.data_dir / "status"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def asn1_path(self) -> Path:
        # Prefer repo asn1/ relative to CWD or package parent
        candidates = [
            Path("asn1") / "bu.asn1",
            Path(__file__).resolve().parents[2] / "asn1" / "bu.asn1",
        ]
        for p in candidates:
            if p.is_file():
                return p
        return candidates[0]

    @property
    def effective_rps(self) -> float:
        return min(self.max_rps, self.hard_cap_rps)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        (self.raw_dir / "ea16").mkdir(exist_ok=True)
        (self.raw_dir / "ea18").mkdir(exist_ok=True)
        (self.raw_dir / "bu").mkdir(exist_ok=True)

    @classmethod
    def for_round(
        cls,
        round_num: int = 2,
        *,
        max_rps: float = 60.0,
        ea16_interval_s: float = 60.0,
        workers: int = 32,
        ufs: tuple[str, ...] | None = None,
        data_dir: Path | str = "data",
        pleito: int | None = None,
        election: int | None = None,
        cycle: str | None = None,
        shard_ids: set[int] | frozenset[int] | None = None,
        n_shards: int = 1,
        node_id: str = "local",
        throttle_on_403: bool = True,
        sample_outside: bool = True,
    ) -> Settings:
        if round_num not in ROUND_PRESETS:
            raise ValueError(f"round must be 1 or 2, got {round_num}")
        preset = ROUND_PRESETS[round_num]
        return cls(
            round=round_num,
            cycle=str(cycle or preset["cycle"]),
            pleito=int(pleito if pleito is not None else preset["pleito"]),
            election=int(election if election is not None else preset["election"]),
            cargo=int(preset["cargo"]),
            max_rps=max_rps,
            ea16_interval_s=ea16_interval_s,
            workers=workers,
            ufs=ufs if ufs is not None else ALL_UFS,
            data_dir=Path(data_dir),
            shard_ids=frozenset(shard_ids) if shard_ids is not None else frozenset({0}),
            n_shards=n_shards,
            node_id=node_id,
            throttle_on_403=throttle_on_403,
            sample_outside=sample_outside,
        )


def parse_uf_list(raw: str | None) -> tuple[str, ...] | None:
    if not raw:
        return None
    parts = [p.strip().upper() for p in raw.replace(";", ",").split(",") if p.strip()]
    unknown = [p for p in parts if p not in ALL_UFS]
    if unknown:
        raise ValueError(f"Unknown UF(s): {', '.join(unknown)}")
    return tuple(parts)

# Enrichment downloads

Resumable downloads of the TSE and IBGE files that sit beside `night.sqlite`. The design, the disk totals, the join keys, and the read-only `ATTACH` are in [docs/enrichment-storage.md](../../docs/enrichment-storage.md).

Downloads go to a folder outside this repository. The command refuses the checkout, `analysis\night.sqlite`, and the Round 1 / Round 2 archive directories.

```text
E:\Brazilelection data\enrichment\
  manifest.json
  raw\tier1\tse\   raw\tier2\tse\   raw\tier3\tse\
  raw\tier3\ibge\  raw\tier3\mds\
  derived\         future enrichment.sqlite, not created here
```

From the repository root, after `python -m pip install -r requirements.txt`:

```powershell
python -m analysis.enrichment --list
python -m analysis.enrichment --dry-run --tier 1 --dest "E:\Brazilelection data\enrichment"
python -m analysis.enrichment --tier 1 --dest "E:\Brazilelection data\enrichment"
```

```bat
python -m analysis.enrichment --dry-run --tier 1 --dest "E:\Brazilelection data\enrichment"
```

```bash
python -m analysis.enrichment --dry-run --tier 1 --dest "$HOME/brazil-enrichment"
```

`--tier` accepts `1`, `2`, `3`, `all`, or `1,2`. `--dataset` accepts a dataset key or a single file id such as `perfil_eleitor_secao_2026_AC`. A completed file is skipped. A `*.part` file is resumed with HTTP Range. `--force` replaces a completed file only after the new copy is complete.

About 8.1 GB for tier 1, 3.2 GB for tier 2, and 16.6 GB for tier 3 (14.4 GB of that is Bolsa Familia). Details are in the storage doc.

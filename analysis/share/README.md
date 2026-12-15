# Brazil 2026 election night

This folder is the analysis extract. `night.sqlite` is the whole dataset. The raw ballot files are not in here, and they are not required to query this database.

In the git repository the same database is stored once, at `analysis/night.sqlite`, through Git LFS. The copy sitting next to this file is only for handing the folder to someone directly, and it is not committed.

It covers the presidential vote only, both rounds:

- Round 1, 4 October 2026. Polls closed at 17:00 Brasília (20:00 UTC).
- Round 2, the runoff, 25 October 2026. Same close.

499,207 polling sections reported in each round. There are 28 areas: the 26 states, the Federal District, and `ZZ` for voters abroad. Municipality values are TSE codes. This file has no municipality names and no candidate names. Candidates are the ballot numbers stored on the ballot. Do not invent names for them.

Built 29 November 2026. One file, about 1.36 GB, no `-wal` sidecar.

## Open it

Any SQLite client works. DB Browser for SQLite is enough. From Python:

```python
import sqlite3

conn = sqlite3.connect("file:night.sqlite?mode=ro", uri=True)
```

`mode=ro` keeps the file unchanged. A check that the copy is intact:

```sql
SELECT COUNT(*) FROM section;        -- 998414
SELECT COUNT(*) FROM section_vote;   -- 3833640
SELECT round, candidate, share FROM final WHERE rank = 1;
-- round 1: ballot 22, 47.026% of valid votes
-- round 2: ballot 13, 51.785% of valid votes
```

## What a share means

`share` and `leader_share` are valid votes only. Blank and null stay out of the denominator. A candidate's share is that candidate's nominal votes divided by all nominal votes.

## Clocks

Every timestamp in `section` is UTC, text, `YYYY-MM-DDTHH:MM:SS.ffffffZ`. Brasília is UTC−3 in October 2026. `minutes_after_close` is minutes after 17:00 Brasília. Negative means the ballot was timestamped before polls closed.

| Clock | Column on `section` | What it is | Use it for the night? |
|---|---|---|---|
| `receipt` | `tse_receipt_utc` | When TSE received the ballot | Yes. This is the arrival clock for both rounds. |
| `avail` | `tse_avail_utc` | When TSE marked the ballot public | Round 2 only. Round 1 times come from state lists saved on 24 October and carry a later republication. Piauí, Santa Catarina and Rondônia show 14–16 October. |
| `download` | `local_download_utc` | When this project saved the file | Round 2 only. Round 1 files were downloaded on 24–25 October, not on election night. |
| discovery | `local_discovery_utc` | When this project first saw the ballot listed | Stored on each section. Not replayed. Same limitation as download for round 1. |

`cumulative` and `call` simply omit the two unusable round-1 clocks. The `call` rows for them explain why.

## Tables

`source` — where the rows came from. Round 2 was downloaded by three machines (`001`, `Adiniz`, `Alp`). The same section often landed on more than one machine. Those copies are already collapsed: one row per section and `bu_hash`, the earliest discovery kept. 388,268 round-2 sections had been saved more than once. `copies` is how many machines held that ballot. There are no revisions (`revision` is 0 everywhere). A later different hash for the same section would have been kept as a new revision. None occurred.

`section` — one arrived ballot. Key: `round`, `uf`, `municipality_code`, `zone`, `section`, `bu_hash`.

- `registered` is voters on the roll at that section.
- `valid` is the sum of nominal votes.
- `blank` and `null_votes` are separate.
- `has_votes` is 1 when the ballot parsed. Both rounds are fully parsed (`has_votes = 0` never occurs).
- `role` is `owned` or `sample` (a section saved by a machine that was not assigned that shard).
- `node_id` is the machine that first discovered it.

`section_vote` — one row per ballot per candidate: `candidate` (the ballot number) and `votes`. Party-list votes are not included. They are not valid votes for president.

`final` — national total from the latest ballot of every section. `rank` 1 is the leader. `share` is of valid votes.

`cumulative` — national running total at the end of each UTC minute that had at least one new ballot, for each usable clock. `registered_out` is registered voters on ballots that have not arrived yet on that clock. The three lock flags are 1 when the ballots still out cannot change that result:

- `lead_locked`: second place cannot catch the leader even with every voter still out.
- `top_two_locked`: third place cannot catch second.
- `majority_locked`: the leader stays above half even if every voter still out votes for someone else.

`cumulative_vote` — the same minute, one row per candidate, with the running vote total. Round 1 has 13 candidates. Round 2 has 13 and 22 only.

`call` — the earliest minute each question was settled, per round and clock. Times are also stored in Brasília. `lead_sticks_registered_pct` is the percent of registered voters already in, not the candidate's share.

## The two call times

Both are read off the national replay. They are not a forecast model.

**Lead sticks.** The first minute at which the leader of the counted valid votes is the final answer, and no later minute takes that lead away. This can be early. Small places report first, and they are not a random sample.

**Locked.** The first minute at which giving every registered voter still missing to the side that needs them cannot change the result. On the night those sizes were not known until each ballot arrived, so this is a retrospective bound: the conservative "could not have been wrong" time.

Round 1 asks who the top two are, because nobody won outright (the leader finished at 47.03%). Round 2 asks who is ahead. There is no state-level call in this file. `cumulative` is the national sum only. A state or city replay has to be built from `section` and `section_vote`.

## Results already in `call`

Brasília time. "In" is the share of registered voters already counted.

**Round 1, receipt time.** Top two are ballots 13 and 22.

- The pair sticks at 4 Oct 17:08, 8 minutes after close, 0.4% of voters in.
- Third place is locked out at 4 Oct 19:18, 138 minutes after close, 77.4% in.
- No outright winner.

**Round 2, receipt time.** Winner is ballot 13 (51.785% to 48.215% for 22).

- The lead sticks at 25 Oct 20:25, 205 minutes after close, 48.0% in.
- Locked at 25 Oct 21:10, 250 minutes after close, 97.7% in.
- Between the close and 20:25 the national lead changes hands. Do not treat the first minutes as the result. At 17:00, ballot 13 leads on a few early sections. Ballot 22 leads for a stretch in the evening. 13 takes the lead back at 20:25 and keeps it.

**Round 2, published time.** Same winner. Lead sticks at 20:25 (47.7% in). Locked at 21:11 (98.0% in).

**Round 2, download time.** Same winner, later, because saving the file lagged TSE. Lead sticks at 20:29 (40.2% in). Locked at 22:47 (97.4% in).

## Final national totals

| Round | Rank | Ballot | Votes | Share of valid |
|---|---|---|---|---|
| 1 | 1 | 22 | 56,104,503 | 47.026% |
| 1 | 2 | 13 | 53,879,538 | 45.161% |
| 1 | 3 | 70 | 3,448,569 | 2.891% |
| 1 | 4 | 14 | 2,675,887 | 2.243% |
| 1 | 5 | 55 | 2,605,148 | 2.184% |
| 2 | 1 | 13 | 64,256,232 | 51.785% |
| 2 | 2 | 22 | 59,826,041 | 48.215% |

Round 1 also has ballots 30, 80, 16, 27, 21, 35, 29 and 28, each under 0.3%. They are in `final`.

Coverage, both rounds: 158,745,079 registered voters.

- Round 1: 119,306,034 valid, 2,300,798 blank, 3,669,003 null.
- Round 2: 124,082,273 valid, 1,430,496 blank, 2,723,305 null.

## Queries

National share, minute by minute, on the receipt clock:

```sql
SELECT minute_utc, minutes_after_close, leader, leader_share,
       sections_in, registered_in, registered_out
FROM cumulative
WHERE round = 2 AND clock = 'receipt'
ORDER BY minute_utc;
```

One candidate's running total:

```sql
SELECT minute_utc, votes
FROM cumulative_vote
WHERE round = 2 AND clock = 'receipt' AND candidate = '13'
ORDER BY minute_utc;
```

A state's final presidential count. This is the same race inside that state, not a separate office:

```sql
SELECT v.candidate, SUM(v.votes) AS votes
FROM section AS s
JOIN section_vote AS v
  ON v.round = s.round AND v.uf = s.uf
 AND v.municipality_code = s.municipality_code
 AND v.zone = s.zone AND v.section = s.section
 AND v.bu_hash = s.bu_hash
WHERE s.round = 2 AND s.uf = 'SP'
GROUP BY v.candidate
ORDER BY votes DESC;
```

There is no index beyond the primary keys. A join like that one over a whole round takes a few seconds. Filtering `round` and `uf` uses the primary key.

## What is left to do

The national replay is done. The open question is whether the national lead could have been called earlier by reading each state's partial share, instead of trusting the raw national tally. Early ballots are not a random sample, which is why the lead-sticks time is the optimistic one.

That work starts from `section` and `section_vote`. Group by `uf` (or `municipality_code`) and by `substr(tse_receipt_utc, 1, 16)`, then accumulate. Do not use round-1 `tse_avail_utc` or `local_download_utc` for a night-of question.

A first clustering forecast for the same question is written up in [../clustering_results/RESULTS.md](../clustering_results/RESULTS.md) and run with `python -m analysis.clustering`. It clusters sections on Round 1 and replays Round 2 on `tse_receipt_utc`. A state-by-state partial-share replay is a separate reading and is still open. The night database is not modified.

# Clustering ballot boxes to call the 2026 runoff

This is a first forecast of the 25 October 2026 presidential runoff from official section results. Round 1, already finished, supplies the profile of each polling section. Round 2 is replayed in the order TSE received the ballots. At each minute the model fills in sections that have not reported yet and adds them to the votes already in. Candidates are ballot **13** and ballot **22**.

## Headline

Final Round 2 result in this extract: ballot 13 **51.785%** (64,256,232 votes), ballot 22 **48.215%** (59,826,041 votes). The 13−22 margin is **+3.570** percentage points. Round 1 two-candidate share of ballot 13, votes for 13 divided by votes for 13 plus 22, was **48.989%**. The national swing on that base is **+2.797** percentage points.

On receipt order, the naive cumulative count first stays with ballot 13 at **2026-10-25 20:25 BRT**, **+205** minutes after the 17:00 close, with **47.969%** of registered voters counted (241,744 sections). That minute and counted share match the `call` table in the night database (2026-10-25 20:25 Brasília, 47.969% of registered voters, 241,744 sections).

At the first checkpoint with at least 25% of the roll counted (reached at 25.2%), the raw count's error for ballot 13 is **-2.25** percentage points and uniform national swing (k=1) is **-0.24**. At 48% counted, just as the raw count locks, those errors are **-1.71** and **-0.16**. Mean absolute error from 5% to 95% counted is **1.39** points for the raw count and **0.18** for uniform swing. Error is predicted share minus the final share, so a negative number means the forecast still has ballot 13 too low.

The earliest clustering call is **level with k=5**. It locks at **2026-10-25 11:21 BRT**, **-339** minutes after the 17:00 close, with **0.077%** of the roll counted (177 sections) and ballot 13 at 50.75% in that minute. From then on the forecast stays at or above 50.75%. At the previous checkpoint (2026-10-25 11:18 BRT) the same forecast had ballot 13 at 31.65%. The raw count reaches the same kind of lock at 48.0% counted (2026-10-25 20:25 BRT).

**Uniform national swing (k=1)** locks at **2026-10-25 17:04 BRT**, **+4** minutes after the 17:00 close, with **0.371%** of the roll counted (905 sections) and ballot 13 at 50.07% in that minute. From then on the forecast stays at or above 50.07%. At the previous checkpoint (2026-10-25 17:03 BRT) the same forecast had ballot 13 at 49.98%. The raw count reaches the same kind of lock at 48.0% counted (2026-10-25 20:25 BRT).

## How the forecast is built

### Features, from Round 1 only

Continuous columns are z-scored (population mean and standard deviation): `r1_share_13`, `r1_share_22`, `r1_share_other`, `r1_blank_null`, `r1_turnout`, `log_electorate`, `mun_r1_share_13`, `mun_r1_turnout`. Region dummies (Norte, Nordeste, Centro-Oeste, Sudeste, Sul, Exterior) are multiplied by 0.60. UF dummies (28 codes, including ZZ for voters abroad) are multiplied by 0.45. Those weights keep a change of region on the same scale as about one standard deviation of a political column. No extra columns were supplied. `build_feature_matrix(..., extra={'income': values})` z-scores each array and appends it, which is where a later census table plugs in.

Round 1 share of ballot 13, of ballot 22, and of every other ballot are shares of valid votes. Blank and null are their share of ballots cast. Turnout is ballots cast divided by the Round 1 roll. `log_electorate` is the log of that roll. `mun_r1_share_13` and `mun_r1_turnout` are the municipality means, weighted by valid votes and by the roll. Sections are equally weighted inside k-means. The forecast later weights them by the Round 2 roll.

On the full extract the national roll is 158,745,079 in both rounds, and 55,722 sections have a different roll. Almost every difference is a handful of voters. The turnout feature uses the Round 1 roll. The imputation weight uses the Round 2 roll, which is the runoff electorate and is known before polls open.

### Clusters

k-means++ on the scaled matrix, sections equally weighted. Several random restarts, seed 0, and the lowest within-cluster sum of squares is kept. k is a parameter. k=1 puts every section in one cluster: uniform national level, and uniform national swing. Empty clusters are reseeded during the fit. The distance matrix is computed in row chunks so k=500 fits in laptop memory.

### Arrival order

The clock is `tse_receipt_utc` on the Round 2 section, the time TSE received the ballot. It is present for every section in the full extract (0 missing in this run). Checkpoints are the end of each UTC minute that contains at least one receipt, the same grain as the `cumulative` table and the published lead-stick time. Inside a minute the section order does not change the checkpoint. Brasília is UTC−3. Polls close at 17:00 Brasília (20:00 UTC) on 25 October 2026.

Every receipt minute was checked against `cumulative` and `cumulative_vote` (317 minutes): sections in, registered voters in, and votes for 13 and for 22 match the night replay exactly.

A random-order baseline draws one permutation of the sections (same seed) and ignores the clock. Checkpoints fall every 0.25 percentage points of the roll. One draw is a baseline, not a Monte Carlo average.

### Level, swing, and the raw count

**Naive.** Share of ballot 13 among valid votes already counted. Blank and null stay out of the denominator, as in `final.share`. This is the official TSE screen.

**Level.** For a cluster that already has valid votes, the cluster share is those votes for ballot 13 divided by those valid votes. Each unreported section in the cluster is given that share. Its expected valid votes are its Round 2 roll times the cluster turnout (valid votes so far divided by roll so far). Reported sections keep their real votes. A cluster with no valid votes yet takes the national share and the national turnout. With k=1 that fallback is the only cluster, and the predicted share equals the naive share (max absolute gap on this run: 1.11e-16).

**Swing.** For an unreported section, predicted share = clip(its own Round 1 two-candidate share + the cluster swing, 0, 1). The cluster swing is the valid-vote-weighted mean of (Round 2 share − Round 1 two-candidate share) on sections already in that cluster. A cluster that cannot yet estimate a swing uses the national swing. A section with no Round 1 votes for 13 or 22 uses the level imputation instead. Expected valid votes use the same turnout as the level model. k=1 is uniform national swing: every unreported section moves by the swing observed in the count so far.

Round 1 two-candidate share is votes for 13 divided by votes for 13 plus 22. Other ballots stay in the feature vector as `r1_share_other`, so sections with a large first-round residue can cluster together. They are left out of the swing base, because adding a swing to a share that still contains those ballots would mix two different denominators.

### What is counted, and what a call is

Fraction counted is registered voters on sections that have arrived, divided by the Round 2 roll. That is the denominator behind `lead_sticks_registered_pct` (about 48% when the raw lead last changed). It is a different number from the share of valid votes and from the share of sections. Both of those are in the CSV.

Ballot 13 is ahead when its predicted share of valid votes is strictly above one half. The call sticks at the first checkpoint from which every later checkpoint is also ahead. That is the suffix rule used for `lead_sticks` in the night replay. An exact tie is not a call. In a two-candidate race the 13−22 margin equals 2 × (share of 13) − 1, so the margin error in percentage points is exactly twice the share error. The margin charts are that multiple of the share charts, drawn because the race is discussed as a margin.

## Results

### Receipt order

| variant | k | call sticks | share err 10% | 25% | 48% | 75% | MAE 5–95% |
| --- | --- | --- | --- | --- | --- | --- | --- |
| naive | — | 2026-10-25 20:25 BRT (48.0%, +205 min) | -1.29 | -2.25 | -1.71 | -0.64 | 1.39 |
| level | 1 | 2026-10-25 20:25 BRT (48.0%, +205 min) | -1.29 | -2.25 | -1.71 | -0.64 | 1.39 |
| level | 5 | 2026-10-25 11:21 BRT (0.1%, -339 min) | -0.05 | -0.55 | -0.56 | -0.29 | 0.37 |
| level | 10 | 2026-10-25 13:57 BRT (0.1%, -183 min) | -0.05 | -0.55 | -0.51 | -0.23 | 0.33 |
| level | 25 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.25 | -0.54 | -0.42 | -0.20 | 0.33 |
| level | 50 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.09 | -0.30 | -0.23 | -0.11 | 0.18 |
| level | 100 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.15 | -0.28 | -0.16 | -0.05 | 0.15 |
| level | 250 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.14 | -0.26 | -0.13 | -0.05 | 0.14 |
| level | 500 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.13 | -0.25 | -0.12 | -0.04 | 0.13 |
| swing | 1 | 2026-10-25 17:04 BRT (0.4%, +4 min) | -0.28 | -0.24 | -0.16 | -0.10 | 0.18 |
| swing | 5 | 2026-10-25 17:04 BRT (0.4%, +4 min) | -0.28 | -0.23 | -0.12 | -0.05 | 0.16 |
| swing | 10 | 2026-10-25 17:03 BRT (0.4%, +3 min) | -0.23 | -0.19 | -0.10 | -0.05 | 0.14 |
| swing | 25 | 2026-10-25 15:32 BRT (0.3%, -88 min) | -0.23 | -0.16 | -0.08 | -0.03 | 0.12 |
| swing | 50 | 2026-10-25 15:32 BRT (0.3%, -88 min) | -0.18 | -0.14 | -0.07 | -0.03 | 0.10 |
| swing | 100 | 2026-10-25 15:31 BRT (0.3%, -89 min) | -0.18 | -0.14 | -0.07 | -0.03 | 0.10 |
| swing | 250 | 2026-10-25 15:47 BRT (0.3%, -73 min) | -0.21 | -0.14 | -0.07 | -0.03 | 0.10 |
| swing | 500 | 2026-10-25 15:47 BRT (0.3%, -73 min) | -0.19 | -0.12 | -0.06 | -0.02 | 0.09 |

Share error is predicted minus final, in percentage points, at the first checkpoint where the counted roll has reached that percent. MAE is the mean absolute share error on checkpoints between 5% and 95% counted, each checkpoint weighted equally.

### One random arrival order

Sections arrive in one seeded shuffle, and the clock is ignored. On this draw the raw count itself locks ballot 13 by a fraction of a percent counted, and the clustering forecasts do too. In the real receipt order the early sections are a biased slice of the country, which is why the raw count there stays wrong until nearly half the roll is in.

| variant | k | call sticks | share err 10% | 25% | 48% | 75% | MAE 5–95% |
| --- | --- | --- | --- | --- | --- | --- | --- |
| naive | — | 0.3% | -0.02 | +0.04 | +0.01 | +0.00 | 0.02 |
| level | 1 | 0.3% | -0.02 | +0.04 | +0.01 | +0.00 | 0.02 |
| level | 5 | 0.3% | +0.05 | +0.04 | +0.00 | +0.01 | 0.02 |
| level | 10 | 0.3% | +0.00 | +0.03 | -0.01 | +0.00 | 0.01 |
| level | 25 | 0.3% | -0.01 | +0.03 | +0.01 | +0.01 | 0.01 |
| level | 50 | 0.3% | -0.03 | +0.00 | -0.01 | -0.01 | 0.01 |
| level | 100 | 0.3% | -0.02 | +0.01 | +0.00 | -0.00 | 0.00 |
| level | 250 | 0.3% | -0.03 | -0.01 | -0.01 | +0.00 | 0.01 |
| level | 500 | 0.3% | -0.03 | -0.01 | -0.01 | +0.00 | 0.01 |
| swing | 1 | 0.3% | -0.07 | -0.05 | -0.04 | -0.02 | 0.04 |
| swing | 5 | 0.3% | -0.03 | -0.01 | -0.01 | -0.00 | 0.01 |
| swing | 10 | 0.3% | -0.02 | -0.01 | -0.01 | -0.00 | 0.01 |
| swing | 25 | 0.3% | -0.01 | -0.00 | -0.00 | -0.00 | 0.00 |
| swing | 50 | 0.3% | -0.01 | -0.00 | -0.00 | -0.00 | 0.00 |
| swing | 100 | 0.3% | -0.01 | -0.00 | -0.00 | -0.00 | 0.00 |
| swing | 250 | 0.3% | -0.01 | -0.00 | -0.00 | -0.00 | 0.00 |
| swing | 500 | 0.3% | -0.01 | -0.00 | -0.00 | +0.00 | 0.00 |

### Cluster separation on Round 1

Shares below are the valid-vote-weighted Round 1 two-candidate share of ballot 13 inside each cluster, then the minimum and maximum across clusters. A wide range means the clusters actually separate first-round preference. Inertia is the within-cluster sum of squares in the scaled feature space, divided by the k=1 total. It is a fit diagnostic, not a vote error.

| k | size min | size median | size max | R1 share min | R1 share max | SS / total | restarts |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 499,207 | 499,207 | 499,207 | 49.0% | 49.0% | 1.000 | 1 |
| 5 | 1,283 | 87,347 | 172,572 | 32.1% | 77.2% | 0.536 | 8 |
| 10 | 1,264 | 58,010 | 73,898 | 29.0% | 78.3% | 0.409 | 8 |
| 25 | 1,241 | 21,795 | 35,234 | 22.7% | 80.7% | 0.304 | 5 |
| 50 | 631 | 10,117 | 15,467 | 20.7% | 84.7% | 0.250 | 3 |
| 100 | 617 | 5,200 | 8,652 | 20.6% | 86.0% | 0.209 | 3 |
| 250 | 45 | 2,057 | 3,887 | 16.0% | 88.3% | 0.164 | 2 |
| 500 | 4 | 1,018 | 2,183 | 14.4% | 91.4% | 0.136 | 2 |

Receipt gaps of 20 minutes or more between −60 and +400 minutes after close: 2026-10-25 17:08 BRT to 2026-10-25 19:03 BRT (115 minutes); 2026-10-25 22:45 BRT to 2026-10-25 23:08 BRT (23 minutes); 2026-10-25 23:21 BRT to 2026-10-26 08:11 BRT (530 minutes). The curves are flat across a gap because no ballot arrived.

## Charts

Dotted vertical lines mark the minute the naive count's call for ballot 13 sticks. The share and error charts use a vertical scale set by checkpoints with at least 1% of the roll counted, so the first few hundred sections, whose shares jump by tens of points, fall outside the frame. Those minutes are in the CSV. On the clock charts the window is 16:45–22:30 Brasília.

![Signed error in ballot 13's share against percent counted. Zero would be the final share.](error_share_vs_counted.png)

Signed error in ballot 13's share against percent counted. Zero would be the final share.

![The same error as a 13−22 margin. Each value is exactly twice the share error.](error_margin_vs_counted.png)

The same error as a 13−22 margin. Each value is exactly twice the share error.

![Signed share error against minutes after the 17:00 Brasília close.](error_share_vs_time.png)

Signed share error against minutes after the 17:00 Brasília close.

![Signed margin error against the same clock.](error_margin_vs_time.png)

Signed margin error against the same clock.

![Predicted share of ballot 13. The call sticks once a line is above 50% and stays there. The dashed orange line is 50%. The dotted line is the final share.](predicted_share_vs_counted.png)

Predicted share of ballot 13. The call sticks once a line is above 50% and stays there. The dashed orange line is 50%. The dotted line is the final share.

![When the call for ballot 13 first sticks. Receipt order is minutes after the 17:00 close (negative means before close). The random-order panel is percent of the roll. The dashed line is the naive count.](call_time.png)

When the call for ballot 13 first sticks. Receipt order is minutes after the 17:00 close (negative means before close). The random-order panel is percent of the roll. The dashed line is the naive count.

## Assumptions

1. The operational arrival order is `tse_receipt_utc`. It is the clock the night replay already treats as usable for both rounds, and on this extract it is filled in for every Round 2 section.
2. Evaluation uses the end of each UTC minute. The published lead-stick time is also a minute. A lead that flipped and flipped back inside one minute would be invisible here, and it would be invisible in `cumulative` too.
3. Fraction counted uses the Round 2 roll. The official “about 48%” figure is this quantity.
4. Shares of the result are valid votes only. Blank and null are features, and they are out of the Round 2 denominator. Round 2 valid votes are ballot 13 plus ballot 22.
5. The swing base is the Round 1 two-candidate share, not ballot 13's share of all first-round valid votes. k=1 is then uniform national swing on a common base. The full-count swing on that base is the gap between the Round 1 two-candidate share and the Round 2 share.
6. Level falls back to the national count when a cluster has no valid votes yet. Swing falls back to the national swing. Both fallbacks use only ballots already in, plus Round 1.
7. Imputed turnout is the turnout of sections already in that cluster (valid votes over the Round 2 roll). Early sections can have an unrepresentative turnout, and that weight then scales every unreported section in the cluster.
8. k-means treats each section as one point. A 40-voter section and a 400-voter section pull a center equally. The forecast weights them by the roll afterwards.
9. Region dummies and UF dummies both enter the distance. Region is a function of UF. The pair makes a cross-region pair slightly farther apart than two states in the same region. Municipality enters as its Round 1 profile, not as a dummy and not as a separate stratum.
10. Round 1 results and both rolls are known before Round 2 night. Round 2 votes enter the forecast only after that section's receipt time.
11. Geography weights are region 0.60 and UF 0.45. Restarts and the random order use seed 0.
12. Candidates are identified by ballot number. This write-up does not assign them names.

## Limitations

- One race. The k sweep describes this night. It is not a hyperparameter chosen on a held-out election.
- A cluster swing estimated from the first few sections is noisy. There is no shrinkage toward the national swing. Large k is the most exposed.
- Until a cluster has at least one reported section, level copies the national count into that cluster. Level and the raw count therefore stay close while many clusters are still silent, and they pull apart once clusters disagree.
- The turnout weight is estimated from sections that have already reported, so it can carry the same early-count bias the share is trying to correct.
- The three Round 1 shares sum to one, so the feature matrix is collinear. k-means does not need a covariance inverse, and the redundant column was kept so the feature list matches the quantities above.
- No census or income table is mounted in this environment. The feature step can append those columns later. This run's clusters are political profile plus geography only.
- The random-order line is one permutation. A different seed would move it.
- The suffix-rule call can lock on a few hundred sections, including before polls close, and the level forecast can cross 50% in a single early minute when one more section arrives. The error columns at 10%, 25% and 48% counted are the stabler reading of the same night.
- Minute checkpoints during the 20:00 hour each add on the order of one percent of the roll, so the call time is only as fine as that minute.

## Reproduce

From the repository root, with the night database fetched from Git LFS:

```bash
git lfs pull
python -m pip install -r requirements.txt
python -m analysis.clustering --db analysis/night.sqlite --out analysis/clustering_results
```

The database is opened with `mode=ro` and `PRAGMA query_only=ON`. The command writes CSV, JSON, PNG, and this markdown into `--out`. It refuses to use a sqlite path as the output. `--max-sections N` draws a development subsample after the full-file total check. `--rebuild-report` redraws the charts and this page from `curves_*.csv` and `run_meta.json`.

This run used k = 1, 5, 10, 25, 50, 100, 250, 500, orders = receipt, random, seed 0, max Lloyd iterations 40.

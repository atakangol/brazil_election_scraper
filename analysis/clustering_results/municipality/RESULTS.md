# Municipality clustering for the 2026 runoff

This run clusters municipalities, not polling sections. The unit is `(uf, municipality_code)`. Round 1 is aggregated to that unit before anything is matched to Round 2. A section's own Round 1 result is not used. Candidates are ballot **13** and ballot **22**.

Municipalities in this run: **5,717**. Sections: **499,207**. Final share of ballot 13: **51.785%**.

## Primary design: live partial municipalities

Sections arrive in `tse_receipt_utc` order, the same clock as the section-level run. A municipality starts informing its cluster when its first section arrives. The cluster sees only those arrived Round 2 votes. An unarrived section keeps its real Round 2 votes once it arrives. Until then:

- **Level:** the unarrived section is given its cluster's Round 2 share, estimated from the arrived votes of municipalities in that cluster.
- **Swing:** the unarrived section is given its municipality's Round 1 two-candidate share plus the cluster swing, clipped to [0, 1]. The cluster swing is the valid-vote-weighted mean of (arrived Round 2 share − municipality Round 1 share) over municipalities that have started reporting. The Round 1 share is the municipality aggregate, not the Round 1 share of the sections that happen to have arrived.

Expected valid votes for an unarrived section are its Round 2 roll times the cluster turnout. A cluster with nothing in yet uses the national arrived share and the national arrived turnout. With k=1, live level equals the raw section count.

k-means uses one point per municipality, equally weighted, on z-scored Round 1 shares of ballot 13, ballot 22, and other ballots, blank/null share, turnout, and log electorate, plus region and UF dummies with the same weights as the section run (0.60 and 0.45). The sweep is k = 1, 5, 10, 20, 50, 100, 250, 500.

## Live results, receipt order

| variant | k | call sticks | share err 10% | 25% | 48% | 75% | MAE 5–95% |
| --- | --- | --- | --- | --- | --- | --- | --- |
| naive | — | 2026-10-25 20:25 BRT (48.0%, +205 min) | -1.29 | -2.25 | -1.71 | -0.64 | 1.39 |
| level | 1 | 2026-10-25 20:25 BRT (48.0%, +205 min) | -1.29 | -2.25 | -1.71 | -0.64 | 1.39 |
| level | 5 | 2026-10-25 17:03 BRT (0.4%, +3 min) | -0.83 | -1.53 | -1.32 | -0.65 | 1.01 |
| level | 10 | 2026-10-25 13:42 BRT (0.1%, -198 min) | -1.02 | -1.52 | -1.21 | -0.57 | 1.01 |
| level | 20 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.95 | -1.36 | -1.03 | -0.49 | 0.90 |
| level | 50 | 2026-10-25 14:02 BRT (0.1%, -178 min) | +0.33 | +0.03 | +0.01 | -0.02 | 0.09 |
| level | 100 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -1.27 | -1.33 | -0.88 | -0.41 | 0.87 |
| level | 250 | 2026-10-25 19:58 BRT (20.3%, +178 min) | -1.49 | -1.59 | -0.83 | -0.34 | 0.97 |
| level | 500 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.17 | -0.92 | -0.42 | -0.07 | 0.54 |
| swing | 1 | 2026-10-25 16:59 BRT (0.3%, -1 min) | -0.14 | -0.47 | -0.36 | -0.16 | 0.27 |
| swing | 5 | 2026-10-25 17:03 BRT (0.4%, +3 min) | -0.10 | -0.45 | -0.31 | -0.12 | 0.25 |
| swing | 10 | 2026-10-25 15:16 BRT (0.3%, -104 min) | -0.09 | -0.44 | -0.32 | -0.12 | 0.25 |
| swing | 20 | 2026-10-25 16:59 BRT (0.3%, -1 min) | +0.01 | -0.40 | -0.29 | -0.11 | 0.23 |
| swing | 50 | 2026-10-25 16:59 BRT (0.3%, -1 min) | -0.11 | -0.42 | -0.30 | -0.12 | 0.25 |
| swing | 100 | 2026-10-25 16:59 BRT (0.3%, -1 min) | -0.20 | -0.39 | -0.26 | -0.09 | 0.23 |
| swing | 250 | 2026-10-25 16:59 BRT (0.3%, -1 min) | +0.14 | -0.37 | -0.21 | -0.07 | 0.23 |
| swing | 500 | 2026-10-25 16:59 BRT (0.3%, -1 min) | -0.38 | -0.51 | -0.25 | -0.08 | 0.35 |

## Live results, one random order

The shuffle uses the same seed as the section run, so both models see the same section order.

| variant | k | call sticks | share err 10% | 25% | 48% | 75% | MAE 5–95% |
| --- | --- | --- | --- | --- | --- | --- | --- |
| naive | — | 0.3% | -0.02 | +0.04 | +0.01 | +0.00 | 0.02 |
| level | 1 | 0.3% | -0.02 | +0.04 | +0.01 | +0.00 | 0.02 |
| level | 5 | 0.3% | -0.01 | +0.02 | +0.02 | +0.01 | 0.02 |
| level | 10 | 0.3% | -0.03 | +0.02 | +0.01 | +0.01 | 0.01 |
| level | 20 | 0.3% | -0.02 | -0.01 | -0.00 | +0.01 | 0.01 |
| level | 50 | 0.3% | -0.03 | -0.00 | +0.01 | +0.00 | 0.01 |
| level | 100 | 0.3% | -0.01 | +0.01 | +0.01 | +0.00 | 0.01 |
| level | 250 | 0.3% | -0.01 | -0.00 | -0.00 | +0.00 | 0.00 |
| level | 500 | 0.3% | -0.01 | +0.01 | +0.00 | +0.00 | 0.00 |
| swing | 1 | 0.3% | -0.08 | -0.07 | -0.05 | -0.02 | 0.05 |
| swing | 5 | 0.3% | -0.03 | -0.03 | -0.02 | -0.01 | 0.02 |
| swing | 10 | 0.3% | -0.03 | -0.02 | -0.02 | -0.01 | 0.02 |
| swing | 20 | 0.3% | -0.01 | -0.01 | -0.01 | -0.01 | 0.01 |
| swing | 50 | 0.3% | -0.03 | -0.02 | -0.02 | -0.01 | 0.02 |
| swing | 100 | 0.3% | +0.03 | +0.02 | +0.01 | +0.00 | 0.01 |
| swing | 250 | 0.3% | +0.02 | +0.01 | +0.00 | +0.00 | 0.01 |
| swing | 500 | 0.3% | +0.00 | +0.00 | -0.00 | -0.00 | 0.00 |

## Completion design, receipt order

A municipality updates its cluster only when its last section has arrived. Until then its arrived sections still count as real votes in the national total, and its unarrived sections are imputed from clusters estimated on completed municipalities only. Small municipalities finish first, so this design sees a biased slice for longer. It is the stricter reading of a municipality unit.

| variant | k | call sticks | share err 10% | 25% | 48% | 75% | MAE 5–95% |
| --- | --- | --- | --- | --- | --- | --- | --- |
| naive | — | 2026-10-25 20:25 BRT (48.0%, +205 min) | -1.29 | -2.25 | -1.71 | -0.64 | 1.39 |
| level | 1 | 2026-10-25 14:10 BRT (0.2%, -170 min) | +5.72 | +1.59 | -1.47 | -0.97 | 2.11 |
| level | 5 | 2026-10-25 20:50 BRT (75.7%, +230 min) | -2.71 | -1.91 | -2.84 | -1.77 | 1.97 |
| level | 10 | 2026-10-25 20:51 BRT (76.8%, +231 min) | +1.69 | +0.19 | -3.27 | -1.86 | 2.17 |
| level | 20 | 2026-10-25 20:51 BRT (76.8%, +231 min) | +0.75 | -0.96 | -1.01 | -1.83 | 1.25 |
| level | 50 | 2026-10-25 20:16 BRT (38.2%, +196 min) | -0.18 | -0.75 | -1.21 | -0.69 | 0.96 |
| level | 100 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.29 | -1.49 | -1.44 | -0.52 | 0.74 |
| level | 250 | 2026-10-25 14:02 BRT (0.1%, -178 min) | -0.73 | -1.00 | -0.42 | -0.62 | 0.72 |
| level | 500 | 2026-10-25 20:13 BRT (34.9%, +193 min) | -1.12 | -1.97 | -0.88 | -0.47 | 1.07 |
| swing | 1 | 2026-10-25 17:07 BRT (0.6%, +7 min) | -1.00 | -0.65 | -0.42 | -0.19 | 0.53 |
| swing | 5 | 2026-10-25 19:15 BRT (2.1%, +135 min) | +0.25 | -0.07 | -0.14 | -0.06 | 0.14 |
| swing | 10 | 2026-10-25 19:19 BRT (2.7%, +139 min) | -0.74 | -0.53 | -0.11 | -0.04 | 0.32 |
| swing | 20 | 2026-10-25 19:09 BRT (1.1%, +129 min) | -0.57 | -0.36 | +0.05 | -0.02 | 0.28 |
| swing | 50 | 2026-10-25 19:09 BRT (1.1%, +129 min) | -0.88 | -0.40 | -0.27 | -0.05 | 0.36 |
| swing | 100 | 2026-10-25 19:09 BRT (1.1%, +129 min) | -0.94 | -0.53 | -0.29 | -0.13 | 0.46 |
| swing | 250 | 2026-10-25 17:07 BRT (0.6%, +7 min) | -0.97 | -0.58 | -0.39 | -0.12 | 0.48 |
| swing | 500 | 2026-10-25 17:07 BRT (0.6%, +7 min) | -0.98 | -0.60 | -0.41 | -0.17 | 0.51 |

## Charts

Charts are the live design. The vertical scale is set by checkpoints with at least 1% of the roll counted, matching the section-level charts.

![Share error versus percent counted](error_share_vs_counted.png)

![Margin error versus percent counted](error_margin_vs_counted.png)

![Share error versus clock time](error_share_vs_time.png)

![Predicted share of ballot 13](predicted_share_vs_counted.png)

![When the call for ballot 13 sticks](call_time.png)

## What this run does not use

No section-level Round 1 vote is joined to a Round 2 section. The municipality Round 1 totals are known before Round 2 night. Round 2 votes enter only after that section's receipt time. The night database is opened read-only.

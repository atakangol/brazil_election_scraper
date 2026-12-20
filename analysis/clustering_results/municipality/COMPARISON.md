# Section-level and municipality-level forecasts

Both runs use the same Round 2 receipt order and the same raw-count baseline. The section model matches each section's own Round 1 result to that section. The municipality model never does that: Round 1 enters only as the `(uf, municipality_code)` aggregate. Best k is the k with the lowest mean absolute share error from 5% to 95% counted, on receipt order. Errors are predicted share of ballot 13 minus the final share, in percentage points.

### Section

| unit / design | variant | best k by MAE | MAE 5–95% | err 10% | 25% | 48% | 75% | call sticks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Section | naive | — | 1.39 | -1.29 | -2.25 | -1.71 | -0.64 | 2026-10-25 20:25 BRT (48.0%, +205 min) |
| Section | level | 500 | 0.13 | -0.13 | -0.25 | -0.12 | -0.04 | 2026-10-25 14:02 BRT (0.1%, -178 min) |
| Section | swing | 500 | 0.09 | -0.19 | -0.12 | -0.06 | -0.02 | 2026-10-25 15:47 BRT (0.3%, -73 min) |

### Municipality, live partial

| unit / design | variant | best k by MAE | MAE 5–95% | err 10% | 25% | 48% | 75% | call sticks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Municipality, live partial | naive | — | 1.39 | -1.29 | -2.25 | -1.71 | -0.64 | 2026-10-25 20:25 BRT (48.0%, +205 min) |
| Municipality, live partial | level | 50 | 0.09 | +0.33 | +0.03 | +0.01 | -0.02 | 2026-10-25 14:02 BRT (0.1%, -178 min) |
| Municipality, live partial | swing | 20 | 0.23 | +0.01 | -0.40 | -0.29 | -0.11 | 2026-10-25 16:59 BRT (0.3%, -1 min) |

### Municipality, completion

| unit / design | variant | best k by MAE | MAE 5–95% | err 10% | 25% | 48% | 75% | call sticks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Municipality, completion | naive | — | 1.39 | -1.29 | -2.25 | -1.71 | -0.64 | 2026-10-25 20:25 BRT (48.0%, +205 min) |
| Municipality, completion | level | 250 | 0.72 | -0.73 | -1.00 | -0.42 | -0.62 | 2026-10-25 14:02 BRT (0.1%, -178 min) |
| Municipality, completion | swing | 5 | 0.14 | +0.25 | -0.07 | -0.14 | -0.06 | 2026-10-25 19:15 BRT (2.1%, +135 min) |

The live design is the primary municipality result: a municipality informs its cluster as soon as one of its sections has arrived. The completion design waits until the municipality's last section arrives before that municipality updates a cluster. Arrived sections stay in the national total either way.

## Takeaways

Section-level swing is the more accurate swing model. Its best MAE is 0.09 points at k=500, against 0.23 for live municipality swing at k=20. At 25% counted the errors are -0.12 and -0.40.

Uniform swing already shows the cost of dropping the section match. Section swing at k=1 has MAE 0.18; municipality swing at k=1, which uses the municipality Round 1 share as the baseline for every section in that municipality, has MAE 0.27.

The best live municipality level fit is k=50 with MAE 0.09. The median MAE across level fits with k greater than 1 is 0.90, so that best fit should be read together with the rest of the sweep. Its suffix-rule call is 2026-10-25 14:02 BRT (0.1%, -178 min).

Completion swing, which updates a cluster only from finished municipalities, has best MAE 0.14 at k=5 and locks at 2026-10-25 19:15 BRT (2.1%, +135 min).

Every swing model above still beats the raw count, whose MAE is 1.39 and whose call sticks at 2026-10-25 20:25 BRT (48.0%, +205 min). Live municipality swing locks at 2026-10-25 16:59 BRT (0.3%, -1 min).

# Bus GPS at request time

Follow-up requested after the [live study](live.md) test was open.
These are exploratory comparisons on the same days, not a second held-out
test. No refit. Data supplied as is by the NTA under CC BY 4.0.

## Request-time protocol

Freeze the 198 A combinations in `rider_routes.csv`. The route key is
company ID and route short name, with both Go-Ahead IDs mapped to 3. Use
only interior stops with equal scheduled arrival and departure. Keep
the original forward matcher, current trip and carried delay rules, and
the same reconstructed pass labels and exclusions. Evaluate every vehicle
snapshot rather than one per five-minute block. Count one opportunity
per trip, stop and check. A stop can recur because the rider can check at
different times. Whole days remain the units of resampling.

Check at 0, 35, 70, 105 and 140 seconds after each fetch and strictly
before the next fetch or midnight. Use the latest TripUpdates poll at
the check. Refresh the band, carried source and trip presence at each
check. Compare the absolute arrival times from A and #191 with both
floored at the check clock. Keep cases already gone. Use separate GPS
source ages at fetch up to 30 and 90 seconds. Age at display is that
age plus elapsed seconds since fetch.

A win requires lower mean and median absolute errors, a positive
2.5th percentile whole-day bootstrap gain, and no increase in mean late
seconds or in the fraction of estimates more than 60, 120 or 180 seconds
late. Require each offset through the chosen offset to pass on development
and test. Also check display ages in successive 30 s ranges, splitting the
last at the maximum attainable age. Report the last uninterrupted passing
range with support on every day. Do not extrapolate beyond 140 s after a
fetch, even after a gap.

For coverage, count seconds of eligible carried arrivals on the 198 choices
even without a usable GPS fix or a passing label. Intersect each pair of
poll intervals with each band's clock interval, using a fresh TripUpdates
poll (under 240 s) from the matching timetable version. The numerator
also requires an accepted upstream position meeting both age limits.
Count seconds exactly up to the supported fetch offset. Also show the
denominator with #191's default boarding cutoff, when scheduled or
carried time is no more than ten minutes past. The unrestricted denominator
can include already passed calls still in the feed. Assume a uniform
request rate per eligible call-second. These are supply measures, not
actual rider traffic or coverage of every route.

## Why these 198 combinations

These earlier comparisons used saved forecasts at fetch time, before the
request-time replay. Keep their original treatment of the baseline,
including arrival estimates in the past. The original 171 GPS A choices
had 427,498 test checks. Mean absolute error fell from 222.04 to 129.58 s,
median from 127.41 to 74.28 s and errors over two minutes late from 13.53%
to 9.53%. The lower whole-day gain was 76.29 s.

On the 32 combinations chosen for GPS B, A passed the original gates on
29 in development and 28 in test. Keep only the 27 in both. On all 32,
mean error fell from 129.05 to 94.70 s in development and from 174.18 to
126.19 s in test. B would bring test error to 111.82 s. The resulting
198 A combinations span 110 routes and need no table of usual times.

### Could we drop the list?

In test, replacing every carried estimate at every horizon made estimates
over two minutes late more frequent for Dublin Bus (8.09% to 8.99%),
Bus Éireann (8.61% to 8.88%) and Waterford (1.79% to 3.94%). Go-Ahead
improved overall (16.53% to 14.34%) but failed 30 to 60 minutes ahead.

Keeping only company bands that passed on both splits gives Dublin Bus
5 to 10 minutes, Bus Éireann 0 to 5 minutes or overdue, Go-Ahead 0 to 30
minutes or overdue, and no Waterford. On 1,116,724 checks, mean error
fell from 214.79 to 132.41 s, median from 118.38 to 72.92 s, over two
minutes late from 10.93% to 8.65%. The lower gain was 68.71 s.

But of 230 routes with at least 100 checks and at least ten each day,
101 worsened on at least one measure. Mean error rose on Bus Éireann 64
and Go-Ahead 185T, median on Bus Éireann 72. On 57 routes more estimates
were over two minutes late, including Bus Éireann 237 (+10.84 percentage
points), Dublin Bus 41B (+7.52) and Go-Ahead 104 (+7.23). These are
observed differences. Individual routes can have few observations.
See `post_test_simple_routes.csv` for all differences by route and
`post_test_simple_bands.csv` for each band. Positive deltas are worse.

### Boarding

On 608,523 of 608,559 frozen test checks arrival and departure were equal.
All but 36 of the 514,531 checks on the 198 A combinations also had equal
times. For the 514,495 equal-time checks mean error fell from 213.07 to
128.46 s and median from 119.84 to 73.00 s. The lower gain was 70.48 s.

| More than | Carried | GPS A | Route and band combinations worse with A |
|---|---:|---:|---:|
| 1 minute late | 23.07% | 19.77% | 20 |
| 2 minutes late | 13.74% | 9.41% | 0 |
| 3 minutes late | 8.28% | 4.75% | 6 |

The upstream carried delay is the same at boarding and alighting. That
identity holds for equal schedules. GPS estimates crossing a position.
It cannot tell whether doors opened, a bus waited or a rider could board.
On the original interior labels we matched the few differing times by
route and all three relative crossing times, checking uniqueness first.

Across non-terminal calls with different times, 13 of 73 usable crossings
with 30 s scheduled dwell were before departure (7 to 32 using the bounds).
For at least 60 s scheduled dwell it was 2,408 of 6,928 (34.8%, bounds
1,664 to 3,116). These include scheduled layovers excluded from the model.
Keep timing points out and avoid showing boarding before their scheduled
departure. Do not promise that a rider can catch a bus.

### Age at fetch alone

On development days, keeping the 198 choices fixed and allowing 30, 60 or
90 s at fetch gave 536,313, 708,860 and 718,578 checks. Mean absolute
error was 112.11, 113.27 and 113.37 s. Over two minutes late was 9.57%,
9.27% and 9.26%. Both longer caps failed the original tests on eight
choices. These are different samples. A phone caching a fresh answer for
another minute faces a separate problem. On the equal-time test checks,
1.10% had passed at fetch and 4.35% by a minute later.
## At request time

With a fix at most 30 s old at fetch, every offset and every tested age
range through 170 s passed on both splits. At 151 to 170 s in development
the one-minute late comparison was close (24.41% carried and 24.39% GPS).
The 90 s fetch cap passed at each offset in aggregate but failed in the
121 to 150 s age range in development (23.78% to 23.85% over a minute
late). Test failed at 181 to 210 s (20.67% to 21.45%). The last continuous
passing range for that variant ends at 120 s. Do not infer safety at
each individual second from binned data.

Each pair below shows carried then GPS A. Offsets and age at fetch are in
seconds. Display age is observed minimum / median / maximum. Mean and
median are absolute errors in seconds. Late columns are percentages above
the threshold. Lower is the day-resampled lower bound on mean improvement
in seconds. Gone is the percentage already past by interpolation.
Fewer polls contribute at 140 s because a new fetch often arrived
earlier. The checks at different offsets are not identical cohorts.

### Development, 7 to 11 December

| Fetch cap | Offset | Checks | Display age | Mean | Median | >1 min | >2 min | >3 min | Lower | Gone |
|---:|---:|---:|---|---|---|---|---|---|---:|---:|
| 30 | 0 | 1,326,461 | 1/20/30 | 183.3/115.3 | 110.3/71.1 | 23.81/21.10 | 14.14/10.26 | 8.32/5.14 | 57.2 | 1.08% |
| 30 | 35 | 1,338,491 | 36/55/65 | 184.2/117.9 | 111.0/72.9 | 24.11/21.59 | 14.43/10.60 | 8.53/5.34 | 55.6 | 2.69% |
| 30 | 70 | 1,280,844 | 71/90/100 | 179.7/123.3 | 105.4/78.3 | 23.47/23.00 | 13.31/11.16 | 7.78/5.69 | 46.3 | 2.55% |
| 30 | 105 | 1,290,435 | 106/125/135 | 181.3/126.2 | 107.8/81.6 | 24.58/24.25 | 13.81/11.72 | 8.00/5.91 | 45.2 | 3.79% |
| 30 | 140 | 402,412 | 141/160/170 | 190.4/134.5 | 112.9/86.9 | 24.60/24.42 | 14.28/12.45 | 8.09/6.28 | 44.8 | 2.81% |
| 90 | 0 | 1,757,692 | 1/23/90 | 181.9/116.5 | 109.0/71.2 | 22.92/20.49 | 13.46/9.97 | 7.85/5.03 | 54.8 | 1.36% |
| 90 | 35 | 1,776,444 | 36/58/125 | 182.7/119.1 | 109.3/73.0 | 23.40/21.15 | 13.73/10.29 | 8.05/5.22 | 53.1 | 3.08% |
| 90 | 70 | 1,700,531 | 71/93/160 | 177.9/124.5 | 103.7/78.6 | 22.92/22.58 | 12.73/10.84 | 7.38/5.57 | 43.5 | 3.02% |
| 90 | 105 | 1,716,746 | 106/128/195 | 179.4/127.4 | 106.4/82.0 | 24.10/23.91 | 13.35/11.53 | 7.59/5.77 | 42.3 | 4.31% |
| 90 | 140 | 530,513 | 141/163/230 | 189.5/136.2 | 111.8/87.9 | 23.93/23.92 | 13.79/12.28 | 7.75/6.19 | 42.1 | 2.78% |

### Test, 14 to 18 December

| Fetch cap | Offset | Checks | Display age | Mean | Median | >1 min | >2 min | >3 min | Lower | Gone |
|---:|---:|---:|---|---|---|---|---|---|---:|---:|
| 30 | 0 | 1,293,496 | 1/19/30 | 209.6/132.8 | 119.1/75.8 | 23.66/20.32 | 14.32/10.02 | 8.72/5.10 | 63.7 | 1.05% |
| 30 | 35 | 1,304,986 | 36/54/65 | 210.2/135.3 | 119.6/77.6 | 23.95/20.76 | 14.57/10.33 | 8.92/5.28 | 62.0 | 2.67% |
| 30 | 70 | 1,246,016 | 71/89/100 | 205.6/141.5 | 113.7/83.3 | 23.36/22.18 | 13.54/10.92 | 8.20/5.65 | 51.2 | 2.50% |
| 30 | 105 | 1,256,693 | 106/124/135 | 207.1/144.5 | 115.7/86.7 | 24.41/23.37 | 14.04/11.47 | 8.42/5.86 | 50.0 | 3.76% |
| 30 | 140 | 393,331 | 142/159/170 | 214.6/153.0 | 120.8/92.6 | 24.67/24.05 | 14.61/12.51 | 8.56/6.32 | 49.7 | 2.88% |
| 90 | 0 | 1,719,859 | 1/23/90 | 209.8/135.0 | 118.2/76.1 | 22.50/19.57 | 13.50/9.65 | 8.17/4.92 | 62.1 | 1.36% |
| 90 | 35 | 1,739,015 | 36/58/125 | 210.4/137.5 | 118.6/77.9 | 22.98/20.21 | 13.74/9.94 | 8.34/5.09 | 60.3 | 3.07% |
| 90 | 70 | 1,662,141 | 71/93/160 | 205.3/143.7 | 112.6/83.8 | 22.56/21.61 | 12.83/10.50 | 7.70/5.44 | 49.4 | 2.99% |
| 90 | 105 | 1,679,212 | 106/128/195 | 206.8/146.7 | 115.0/87.4 | 23.69/22.88 | 13.45/11.18 | 7.90/5.63 | 48.1 | 4.29% |
| 90 | 140 | 525,421 | 142/163/230 | 216.2/156.5 | 121.2/94.0 | 23.68/23.27 | 13.97/12.13 | 8.10/6.12 | 47.7 | 2.81% |

### Coverage

Apply all three conditions. The position was at most 30 s old at fetch,
the fetch was at most 140 s ago and the position is at most 170 s old
now. Supersede it immediately at the next poll. Suppress stale or absent
TripUpdates, recheck source and band, and never move the ETA into the
past. All rows use the same fixed combinations.

| Fetch cap | Display cap | Development, all | Test, all | Development, boarding | Test, boarding |
|---:|---:|---:|---:|---:|---:|
| 30 s | 30 s | 2.47% | 2.35% | 3.43% | 3.29% |
| 30 s | 170 s | 28.18% | 26.33% | 39.19% | 36.81% |
| 90 s | 120 s | 26.80% | 25.29% | 37.27% | 35.36% |

For the 30/170 s rule on test days this is 261,157,090 of 991,978,977
eligible seconds, or 260,815,557 of 708,521,513 with the boarding cutoff.
Coverage excludes trips without current carried times and calls outside
the list. It counts every eligible call independently of query limits.

## Reproduction

Run in the data directory after the [live study](live.md), pointing
`scripts` at this directory of scripts. The first step reads the saved
forecasts, regenerates the comparisons and produces the fixed choices.
Compare with the committed list. Each replay writes local arrays in its
own directory. The score step reads those arrays and writes aggregate
`rider/metrics.csv` and `rider/coverage.csv`. Use a fresh output directory
for a changed replay.

```sh
python "$scripts/live_followup.py"
cmp choices.csv "$scripts/rider_routes.csv"
python "$scripts/rider.py" 1207 1208 1209 1210 1211 1214 1215 1216 1217 1218
python "$scripts/rider_score.py"
```

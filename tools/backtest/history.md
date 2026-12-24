# Bus history pilot

These definitions precede the results. NTA vehicle positions and GTFS, supplied
as is under CC BY 4.0. All days are full Dublin civil days. Use only material
received that day. No filling the gaps between days. Keep 2 December out until
the missing vehicles are explained. Pilot days are 18 and 19 November and 10
and 16 December 2026. Do not tune a forecasting model on these results.

## Denominators and checks

Count scheduled starts that day for Dublin Bus, Bus Éireann, Bus Éireann
Waterford and Go-Ahead Ireland, with service exceptions applied. Use the feed
in effect at departure, estimating each switch from the first vehicle poll
with the new version. Use Dublin noon minus 12 hours plus elapsed GTFS seconds.
Keep the whole scheduled stop list, including calls beyond the export boundary,
in the denominator. Report GPS coverage of these trips and calls. Cancellations
remain in the denominator. A scheduled start need not have run.

Join every observation to its own feed. Group on trip ID, service day and
vehicle, never the fragmented realtime key. Don't join incompatible patterns,
different vehicles or different trip IDs across a feed switch. Only count a
scheduled call once. Exclude conflicting vehicles from the passing estimates.
Separate unknown trip IDs, wrong service days, route mismatches and evidence of
off-route travel. These are warnings, not a count of proven mislabelling.

Count polls by fetch time, flag gaps over 4 minutes including day boundaries.
Without fetch logs these are holes in the export, not known failed requests.
Measure age at receipt, repeated source timestamps, gaps between distinct
source times, exact coordinate repeats on a new timestamp and runs frozen for
at least 5 minutes. Flag reporting over 15 minutes past scheduled finish near
the terminus as possible stale assignment. A delayed bus can also do this.

## What counts as a pass

Estimate crossing the stop's position along the route, compared with scheduled
arrival. This cannot prove a door opening, pickup, dwell or departure. Project
stops in sequence and vehicles in source order onto their own GTFS shape.
Allow at most 150 m lateral offset. Reject unresolved competing stretches,
backtracking beyond 30 m of noise and jumps over 35 m/s. Do not bridge rejected
fixes. Reject future source times. Never invent a position from a poll that
repeats a source time. Flag conflicting fixes and gaps.

Use the last upstream and first downstream fixes. Interpolate by distance,
keeping both source times. The interval is conditional on correct matching
and continuous forward motion. No smaller bound follows from the GPS. Count
brackets up to 120, 180 (primary) and 300 seconds. Separate first and last
stops, scheduled dwell of 60 seconds or more, and the 600 m margins at both
ends. Keep these out of the main history. Give both all-call and eligible
interior-call coverage. Exclude explicit skips or cancellations known before
the bracket from history. Unknown does not imply served.

## Checks and claims

Drop alternate distinct fixes from each stream, rematch independently and
compare common stops. Report absolute movement (median and 90th percentile),
overlap, containment of the dense estimate in the thinner bracket and the
reverse. Use 180 s for the dense result and show both 180 s and 300 s for the
thin one. Also test the inferred crossing of the omitted fix's distance against
its source time. Neither test measures absolute accuracy against a door sensor.

Compare the latest direct NTA stop prediction fetched before the estimated
pass, separately before the lower bound. Prefer arrival time then arrival
delay, with departure as fallback. No carrying or looking past a withdrawal.
Report agreement and coverage, never treat forecasts as observations.

Group by operator, route short name, direction, stop ID, weekday/Saturday/Sunday
and scheduled local hour. Use the median signed delay rounded to minutes.
Show sensitivity at 3, 5 and 10 earlier passes. Require at least 10 passes
over at least 3 earlier days for a candidate claim, and the median lower and
upper bounds must be no more than 2 minutes apart. Score each later day only
against earlier whole days. Report support among eligible schedules, error
against later passes, the share within 3 minutes, and the timetable baseline
on the same calls. Also compare with the later day's group median. With only
four weekdays this can reject a rule, not prove general reliability.

## Implementation decisions before projecting

Exclude both 1 and 2 December. The supplied logs showed normal poll counts but
roughly half the rows until the afternoon timetable switch on the 2nd.
Timetable mismatch is plausible. There are no rejection counts to prove it.

Treat alternative projections within 20 m of the closest offset on stretches
over 75 m apart as contenders. Use forward and reverse order constraints to
remove impossible choices. A bracket must advance at least 30 m. No motion
is inferred across conflicting fixes, unresolved stretches or implausible
jumps. Where several segments cross the same stop, keep none. Use odd
numbered fixes for the thinner trajectory. Compare the omitted fix only when
its location projects uniquely and lies between the retained ones.

## Reproduction

Run in the data directory using Python 3.14, pandas 2.3.3 and NumPy 2.5.5.
Keep GTFS ZIPs in ../gtfs, and the position and prediction change exports as
pos/YYYY-MM-DD.csv.gz and pred/YYYY-MM-DD.csv.gz. Exports are cut on fetched
UTC seconds. These four dates have zero UTC offset. The cache and results
directories contain local research data. Keep both out of git.

```sh
python bus_schedule.py 100 2026-11-18
python bus_schedule.py 101 2026-11-18 2026-11-19
python bus_schedule.py 102 2026-11-19
python bus_schedule.py 123 2026-12-10
python bus_schedule.py 125 2026-12-10
python bus_schedule.py 130 2026-12-16
python bus_schedule.py 131 2026-12-16
days="2026-11-18 2026-11-19 2026-12-10 2026-12-16"
python bus_history.py $days
python bus_agreement.py $days
python bus_summary.py $days
python bus_usual.py $days
python bus_usual.py --quarantine $days
```

All matching is retrospective. The reverse order check in `ordered` can use
later fixes. Even the thin run uses its later retained fixes. Never use these
matches as live inputs. The NTA comparison uses the latest change received
strictly before the cutoff. The later `last_seen` field plays no part.
In the chronology check, only completed previous days contribute to the median.

The quarantine run is an exploratory sensitivity check added after seeing
December's disjoint intervals and implausibly early trips. Exclude a trip when
one of its 180 s interior brackets lies entirely more than an hour ahead of
schedule or misses its independently thinned 300 s bracket. Keep the primary
figures visible.

## Data quality

The four days cover Wednesday and Thursday twice. The cohort is scheduled
starts from that day's service calendar before the next midnight. It excludes
carry-in and trips starting at 24:00 or later, and keeps subsequent calls of
the selected trips. A trip present on both sides of a feed switch can use fixes
from both only with the same trip ID, stop list, times, route and geometry.
The check dropped 303 incompatible fixes on 10 December. The stored exports
cannot reveal how many vehicles the original collector rejected.

| Date | Vehicle rows | Polls | Gaps over 4 min | Median source gap | 95th percentile | Trips with coordinates / scheduled | Multiple vehicles |
|---|---:|---:|---:|---:|---:|---:|---:|
| 18 Nov | 533,173 | 621 | 1 | 143 s | 187 s | 15,582 / 17,064 | 430 |
| 19 Nov | 537,124 | 629 | 2 | 141 s | 188 s | 15,467 / 17,061 | 402 |
| 10 Dec | 491,029 | 587 | 2 | 142 s | 220 s | 15,020 / 17,048 | 459 |
| 16 Dec | 502,800 | 595 | 1 | 141 s | 236 s | 14,822 / 16,945 | 412 |

A new source timestamp can still refer to the same point. Stationary buses
include traffic, dwell and possible freezes. The longest gap between polls
was 594 s. The daily median age at receipt ranged from 24 to 27 s, the 95th
percentile from 382 to 405 s. Zero coordinates in November count as missing.
Every unknown trip ID in these four exports was marked added. No scheduled
ID was missing, inactive on its own day or inconsistent with its route.
That checks the identifier, not whether the vehicle was assigned correctly.

For 1 and 2 December, the supplied collector counts were 591 and 598
successful polls with zero logged failures. Much of the daytime had 450 to
560 rows per poll. The 2 December hourly means rose to 858, 1,122 and 1,238
from 15:00 to 17:59 UTC. Version 115 was imported from 15:03 to 15:21.
The drop began during version 113 and persisted through 114. This is
consistent with a calendar or trip ID mismatch. The exports alone cannot
separate upstream omissions from filtering.

Across 2,064,126 rows from 2,432 polls, 191,364 repeated the source timestamp.
There were 82,783 new timestamps with identical coordinates and 15,116
stationary stretches of five minutes or more. No same-time coordinates
conflicted within a trip and vehicle. Of 59,188 single-vehicle runs, 8,382
had a source fix within 150 m along the line of the final stop more than
15 minutes after scheduled finish. In 6,433 runs a near-terminal fix was
still being repeated at least five minutes later and past that finish
threshold. These flags overlap. Neither proves the trip finished.

Of 1,756,594 fixes considered for matching, 69,655 were missing or off the
line, 25,035 failed the order or ambiguity check, 47,156 moved backwards
beyond tolerance and 755 implied a speed over 35 m/s. At least one off-line
fix appeared in 19,133 runs. Reject the affected segments. A single bad fix
does not make the entire trip a wrong ID.

## Coverage and timing

Of 68,118 scheduled trips, 60,891 (89.4%) had a position and 1,703 of
those had more than one vehicle. These are counts of scheduled calls with
a geometric crossing candidate before checking the prediction feed.

| Call type | Scheduled | Up to 120 s | Up to 180 s | Up to 300 s |
|---|---:|---:|---:|---:|
| Interior | 2,519,059 | 229,576 | 1,681,014 | 1,993,630 |
| First | 68,118 | 501 | 3,354 | 4,608 |
| Last | 68,118 | 5,102 | 11,271 | 12,433 |
| Scheduled dwell ≥60 s | 11,641 | 1,009 | 6,738 | 7,866 |
| Other end margin | 123,981 | 12,072 | 63,240 | 73,782 |
| Unmapped | 23,684 | 0 | 0 | 0 |
| All | 2,814,601 | 248,260 | 1,765,617 | 2,092,319 |

Interior coverage was 9.1%, 66.7% and 79.1% respectively. At three minutes
it was 77.8% and 75.8% in November, then 55.9% and 57.3% in December.
Longer gaps in December reduced the chance of a bracket under the cutoff.
Treat any crossing at a terminus or layover as diagnostic only. A bus can
park there for several polls.

| Operator | Trips with coordinates / scheduled | Interior brackets / scheduled | Share |
|---|---:|---:|---:|
| Dublin Bus | 29,828 / 31,512 | 1,092,962 / 1,569,642 | 69.6% |
| Bus Éireann | 20,892 / 25,428 | 330,829 / 563,307 | 58.7% |
| Bus Éireann Waterford | 1,043 / 1,108 | 12,094 / 16,424 | 73.6% |
| Go-Ahead Ireland | 9,128 / 10,070 | 245,129 / 369,686 | 66.3% |

Removing skips, withdrawals and tied changes known before the lower bound
left 1,675,945 candidates, 59.5% of all calls and 66.5% of interior calls.
Only stop changes are available. They cannot rule out every cancellation.
The sensitivity check removed another 13,170 candidates across 427 suspect
trips, leaving 1,662,775 (59.1% of all calls). In 1,140 brackets even the
upper end was over an hour early. Stored identifiers alone are insufficient.

### How trustworthy is a crossing?

The median bracket was 141 s and the 90th percentile was 161 s. For each
interpolation the larger distance in time to either end is the conditional
worst error. This was 107.5 s at the median and 143 s at the 90th percentile.
Keep the actual endpoints. Half the interval is not a bound for a point
near one end.

| Thin limit | Common interior calls | Median movement | 90th percentile | Dense point inside thin bounds | Thin point inside dense bounds |
|---|---:|---:|---:|---:|---:|
| 180 s | 4,495 | 4.5 s | 21.4 s | 4,494 | 4,009 |
| 300 s | 1,167,766 | 8.7 s | 37.4 s | 1,167,328 | 1,039,948 |

Only 4,495 common calls survived three minutes on both sides. The wider
check put 99.96% of dense points inside the thin bracket. The thinner fixes
are a subset, so this is partly mechanical. In reverse it was 89.05%.
There were 436 disjoint intervals and the largest shift was 7,587 s.
Do not score these as truth. The two estimates can pick different parts
of a route. Even agreement cannot validate a shared wrong trip assignment.

At 424,719 uniquely placed omitted fixes with a retained bracket of at most
300 s, daily median absolute time errors were 25.2 to 26.5 s and daily
90th percentiles 71.5 to 74.7 s. At 180 s just 3,134 probes remained, with
daily medians 14.6 to 14.9 s. These probe moving vehicles, not stop dwell.
There is no independent observation of the true stop arrival.

### Agreement with the NTA

Of the 1,681,014 interior brackets, 733,023 (43.6%) had a direct prediction
received before the interpolated crossing. The median absolute difference
was 65.4 s, the 90th percentile 404.1 s. The median signed prediction was
39.6 s earlier. 336,091 fell inside the interval and 556,212 were within
three minutes of the point estimate. The daily median time since the last
change was 9 to 11 minutes. A change log does not prove a prediction was
still being reported.

Using only changes received before the lower bound leaves 656,815 pairs.
The median absolute difference rose to 90.0 s and the 90th percentile to
460.7 s. 240,457 predictions fell inside the bracket and 463,468 were within
three minutes. Neither comparison is a live forecasting backtest.

## Can we say how late a bus usually is?

No rider-facing claim yet. The first day supplied history only. The next
three days had 1,888,583 eligible scheduled calls. Each row below scores
only later calls with a usable bracket and the stated amount of prior
history. The timetable column uses those same calls.

| Earlier passes | Supported scheduled calls | Later passes scored | Median absolute error | Timetable | Within 3 min |
|---|---:|---:|---:|---:|---:|
| 3 | 1,353,311 (71.7%) | 862,573 | 164.8 s | 177.4 s | 458,358 |
| 5 | 875,083 (46.3%) | 545,815 | 168.1 s | 177.0 s | 286,549 |
| 10 | 263,564 (14.0%) | 163,947 | 180.7 s | 174.5 s | 81,722 |
| 10, three days and narrow median interval | 8,732 | 5,536 | 166.4 s | 158.3 s | 2,926 |

Only 16 December had three earlier days. Of 34,372 groups with ten passes
over three days, 1,648 met the interval rule. The 8,732 supported calls
were 1.39% of that day's 627,830 eligible calls. For the 5,536 later passes,
52.9% were within three minutes against 54.5% by timetable. Depending on
where the true crossings fell in their intervals, the history figure could
range from 35.4% to 64.8%. Mean absolute error did improve from 265.9 to
241.9 s. Excluding suspect trips did not reverse the median result (169.1 s
against 158.7 s).

The later median was within three minutes in 1,069 of 1,635 groups (65.4%).
For the specific claim of six minutes late, only 44 of 91 later group
medians and 102 of 313 individual passes were within three minutes. A
narrow bracket around a historical median does not measure variability
across days. This pilot cannot establish a minimum reliable sample size.
There are no weekend tests and the later days are close to Christmas.

## Proposed storage

Run a retrospective job after a complete day, using archived versioned
timetables. Store one record per feed version at departure, service date,
trip, vehicle and stop sequence. Retain the stop ID, operator, route,
direction, scheduled arrival, the two source times and their feed versions,
the two fetch times, interpolated crossing, quality flags and method version.
Keep the vehicle identifier internal. Exclude ambiguous runs, skips,
termini, layovers and disjoint or implausible intervals from publishable
aggregates. Index accepted rows by operator, route, direction, stop,
day type, hour and service date. Recompute affected dates when the method
changes. This is a proposal only. No collector or schema change was made.

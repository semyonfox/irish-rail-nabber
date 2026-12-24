# Bus GPS replay

Protocol before any item 1 score. Data supplied as is by the NTA under
CC BY 4.0. All dates in 2026. Use 12, 13, 16, 17, 18 and 19 November for
initial history, 20 November and 7 to 11 December for development, 14 to
18 December once for testing after freezing. Each date adds to history
only after it is complete. These dates are all weekdays and on UTC.
Correction before scoring, after examining identity counts. Move 20 November
to training only. Commit af4b2d0 (#111, 24 November) explains why the old
keys mix unrelated trips. Of 1,263,764 presence rows that day, 389,856
lack a mapping and 554,806 map to more than one trip. Even among keys
mapping to one trip, there were 53,859 duplicate trip and poll combinations
on that service day. Rebuild that day without presence filtering, as for
the six earlier training dates. Decide on five days, 7 to 11 December.
All five have zero duplicate resolved trip polls. Treat dates through
25 November as affected. Match histories by vehicle, service date and
trip ID, never by realtime trip key. Around 2 to 3.5% of December
presence rows lack a resolved trip ID. Added services carry no trip ID.
Those rows are outside the scheduled cohort and are not missing trips.

The earlier retrospective study included 10 and 16 December, so its label
coverage and NTA agreement on those days are already known.

## Clocks and targets

Use the first Vehicles poll fetched in each five-minute UTC block. The check
clock is that fetch time and GPS delay uses the source time. Only positions
in the checked snapshot can supply an estimate. Use a separate forward pass
on the vehicle's known fixes within its feed version, day and trip. It may
use the full static shape and stop list. It may not resolve a crossing from
a future fix. Never use retrospective matching to choose a live source.
Compare positions on the same input sequence against the two-way matcher
afterwards. Report refusals and differences over 30 m.

Only judge a scheduled stop downstream of the current projected position.
Use minutes from the check to scheduled arrival for bands (0,5], (5,10],
(10,20], (20,30] and (30,60]. Keep the first qualifying check per trip,
stop sequence and band. Do not select checks relative to the true pass.
Use arrival estimates at the target. Exclude current skips and cancellations.
The truth is item 2's interior crossings with source brackets up to 180 s,
including its suspect-trip exclusions. Matching to truth happens only for
evaluation and training. Quantify the share of scheduled candidates with
truth. Add two bands where the scheduled time has passed but the live
position is still upstream, up to 5 minutes overdue (including exactly
due) and more than 5 minutes overdue. Select as above, including errors
where the bus had already passed. Count passes by the check, those certain
by the upper bound and those possible by the lower bound. Keep #191's
actual reported or carried arrival even when already past. For overdue NONE
there is no current ETA to beat. Show GPS error and the past timetable
only as a diagnostic and make no win claim. This tests arrival at an
intermediate target, not boarding availability or #191's boarding cut-off.

## Sources

The stop export cannot establish trip presence. On 10 December all 1,025,867
stop changes have equal fetched and last_seen. Instead use the separate trip
presence export. Reproduce the current rule at origin/feat/my-trip-buses
7ea77b2 by matching the active version, trip ID and service date at the
latest TripUpdates poll fetched by the check. Ignore changes after that poll.
Use the latest stored change at each stop for the current trip, including
earlier changes not repeated at the latest poll. Disregard a previous run
after a gap of 30 minutes. Exclude stale polls at four minutes. Unmapped
keys cannot prove presence. Treat a trip absent from the latest poll as
NONE, with the timetable as the comparison. The bare live-only query would
omit that trip. Separate absence from present trips without a usable delay.
No future last_seen or trip-key information supplies an estimate.

At a reported stop prefer arrival then departure, upstream prefer departure
then arrival. Absolute times take precedence over delay fields. Discard
delays below -3600 s. A skip upstream does not break propagation. A missing
delay or NO_DATA does. Keep REPORTED as a diagnostic only.

GPS A uses elapsed seconds at the source time minus the scheduled time
interpolated from the upstream departure to the downstream arrival along
the shape. Add that delay to the target schedule. Decline ambiguous or
off-line positions, backward motion over 30 m, jumps over 35 m/s, positions
within 600 m of an end and schedule discrepancies over an hour. Compare
maximum source ages 30, 60, 90, 120 and 180 s on development days.

GPS B adds the historical median residual (target pass minus GPS A) at that
position. Use the preceding stop and target as the pair, grouped by company,
route, direction and local hour, then drop hour, then use route and direction
by forecast band, then company by band. Only earlier weekdays enter.
Floor GPS A and B at the check clock, after applying any correction
to the raw delay. Fit the correction on raw residuals, using at least
10 samples per group and otherwise no adjustment at the coarsest level.
Take the first otherwise eligible check up to 180 seconds old in a band
before testing stricter age limits. Do not retry after the age cut.

## Decisions

Report mean and median absolute error, mean positive and negative error
magnitudes over all pairs, fractions over 120 s on either side, and absolute
errors at both source times. Also show the nearest and furthest possible
error within the interval. Positive means the predicted time is too late
and a passenger could miss the bus. Compare paired predictions on identical
calls. Resample whole days with replacement, using the lower 2.5th percentile
of the pooled mean gain. Require a positive lower bound, better mean and
median error, no larger mean positive error or fraction over two minutes
too late. Check both company and route within source and band, with support
on every day. Freeze choices before opening test scores. No switching
between A and B on the test set. Show how often each would have helped.

The same GPS can mislabel both answer and input. Recheck using only cases
where the bracket starts strictly after the check, then against the last
direct NTA change before the lower bound. Also count disagreements with
that second clock and compare gains on matched calls. This is a separate
feed, not an independent door sensor. The size of shared assignment bias
is not identifiable from these feeds alone.

For each age cap, require at least 100 matched checks and at least 10 per
day per cell. Pick the qualifying model with the lowest mean absolute error
for each company, source and band, then keep routes meeting the same tests
for that model. Choose one age cap by the total paired seconds saved across
these retained development cells, breaking ties in favour of fresher fixes.
If none qualify, use the cap with greatest total savings before the route
gate for diagnosis. Apply the frozen choices and route list on test. Check
the whole selected policy, companies and individual routes again. A failure
keeps the existing source. Do not select any new route using test results.

## Reproduction

Use the [history pilot](history.md) environment, GTFS archives and daily
position and stop change exports. Also put the trip presence exports for
development and test in `presence/YYYY-MM-DD.csv.gz`. They contain
`feed_version_id,trip_id,service_date,fetched,schedule_relationship,ids_for_key`.
Resolve the identity from stop observations in the same version on the same
and preceding days. Keep only unambiguous keys. Carry no state across midnight.
The archive does not distinguish an empty successful poll, an unresolvable
key, an unusual start time or the actual cleanup instant after an absence.
Joining by version, trip and service date assumes one matching scheduled
instance. Do not equate absence in these exports with cancellation.

Run from an empty working directory with the input subdirectories in place
and ZIPs in `../gtfs`. Use the absolute path to this directory of scripts
in `scripts`. The inputs step verifies each ZIP and caches active services
and stops. A partial day is only reusable after its completion marker.
Use a fresh working directory when changing the method.

```sh
python "$scripts/live_trials.py" 1112 1113 1116 1117 1118 1119 1120 1207 1208 1209 1210 1211
python "$scripts/live_report.py"
cat frozen.json
python "$scripts/live_trials.py" 1214 1215 1216 1217 1218 > heldout.log
python "$scripts/live_report.py" --test
python "$scripts/live_checks.py"
```

Record stdout for matcher and label coverage. The forward matcher uses
the first received coordinates for each increasing source time. At a check
it refuses conflicting repeats. It drops a candidate stretch that would
require excessive speed or reverse motion from the last accepted fix.
It needs exactly one surviving stretch. The diagnostic applies the pilot
trajectory matcher to those same distinct inputs separately, including
later fixes. All shapes and model grouping keys come from the version of
the vehicle poll. Merge the two Go-Ahead agency IDs 03C and 3. Use route
short name within company. Match labels only on compatible trip versions,
sequence, stop ID and scheduled arrival. The seven history days
have no usable presence exports, so their training samples use the pilot label
exclusions without a second check for live skips.

The CSVs are aggregates. In `*_cells` and `*_company`, source 0 means no
current trip, 1 current NONE, 2 CARRIED_FORWARD and 3 REPORTED. Bands 0
to 4 are the five future bands in order, 5 and 6 the two overdue bands.
`base` is the current arrival, or the timetable as a reference where no
live time exists. `early` and `late` are seconds per check including zeroes,
`early120` and `late120` percentages. `left` and `right` use the lower and
upper bracket times. `best` and `worst` allow any pass inside each bracket.
For a pair of estimates the difference of absolute errors is monotone in
the true time, so `gain_min` and `gain_max` average the smaller and larger
paired gain at the two endpoints. These are sensitivity bounds, not
confidence intervals. `lower` is the exact weighted bootstrap quantile,
enumerating all ordered samples of whole days with equal probability.

`*_selected_route` scores the fixed route list. `*_policy` pools it.
`*_future` excludes overlapping brackets. `*_at_forecast` uses the last
direct change before the interpolated pass and `*_lo_forecast` the last
before the lower bound. Their `_gps` counterparts use the same pairs
against the interpolated pass. Each direct comparison uses changes even
when old. Neither archive proves the vehicle opened its doors.

## Frozen decision before the test

The 30 s age cap retained 5,194,008 of 6,795,773 labelled development
checks. The 293 route and band choices cover 157 routes, all with carried
delays. The selected 634,908 checks saved 48,633,209 absolute seconds.
The other caps saved 23.5 to 23.8 million seconds each after applying the
same gates. Keep REPORTED and both kinds of NONE unchanged.

GPS A for Dublin Bus 5 to 10 minutes, Bus Éireann 0 to 5 and both overdue
bands, Waterford 0 to 5. For Go-Ahead use B up to 10 minutes and up to 5
overdue, A for 10 to 30 minutes and more than 5 overdue. These apply only
on the selected routes. Recheck the pooled policy, each selected company
and band, and each selected route and band. Drop failures. Keep the full
frozen score visible. Any estimate for a subset retained after this test
is descriptive and needs a fresh test before a roll-out.

Frozen JSON SHA-256
`bbe3bee24945095b7d11c7b9ea10c4e4fb02596aaf912237a818cda736f0077b`.

Before opening the held-out results, add a sensitivity check for
arbitrarily wrong GPS labels. For baseline b, GPS g and pass t, the paired
gain |b - t| minus |g - t| cannot fall below -|b - g|. Give the worst
remaining mean gain if the most influential 1%, 5% or 10% of pairs are
wrong, and the minimum number that could erase the gain. This is a stress
test on pairs and cannot tell us the number of wrong trips.

## Held-out results, 14 to 18 December 2026

**Use position estimates selectively for carried arrivals.** The rule
fixed on development improved 608,559 matched checks across the five
weekdays. The number of checks each day ranged from 115,253 to 131,859.
Scores below include failures. A check is one trip, stop and band, so a
single journey can contribute many checks.

| Measure | Carried delay | Frozen GPS rule |
|---|---:|---:|
| Mean absolute error | 212.5 s | 126.3 s |
| Median absolute error | 117.9 s | 70.4 s |
| Too early, seconds per check | 166.2 | 92.9 |
| Too late, seconds per check | 46.3 | 33.4 |
| More than 2 min early | 36.70% | 23.36% |
| More than 2 min late | 12.74% | 8.88% |
| Mean absolute error at first / last possible pass | 209.3 / 246.2 s | 138.0 / 161.3 s |
| Best / worst mean anywhere in bracket | 159.2 / 285.3 s | 81.1 / 202.0 s |
| Best / worst median anywhere in bracket | 56.0 / 193.0 s | 11.3 / 149.0 s |

GPS was closer on 70.3% of comparisons with interpolated passes. Mean
paired improvement was 86.2 s. The lower whole-day resampling bound was
71.6 s. Allowing any true time inside each bracket, paired improvement
ranged from 50.4 to 105.9 s. These are averages. A small difference on
one bus is inconclusive.

### What changes by operator

Each pair shows carried then GPS on the frozen list. Errors are in seconds.
The last column counts routes passing both the operator and route tests.
Band boundaries are defined above. Waterford improved the mean but made
errors over two minutes late more frequent.

| Operator | Minutes | Model | Checks | Mean | Median | Over 2 min late | Routes |
|---|---|---|---:|---:|---:|---:|---:|
| Dublin Bus | 5 to 10 | A | 237,979 | 244 / 107 | 139 / 67 | 10.3 / 6.6% | 26 |
| Bus Éireann | 0 to 5 | A | 72,712 | 176 / 122 | 91 / 58 | 7.5 / 4.5% | 56 |
| Bus Éireann | 0 to 5 overdue | A | 45,616 | 189 / 117 | 95 / 44 | 5.6 / 3.1% | 42 |
| Bus Éireann | over 5 overdue | A | 16,898 | 266 / 164 | 150 / 68 | 6.3 / 4.3% | 18 |
| Go-Ahead | 0 to 5 | B | 40,162 | 156 / 100 | 80 / 51 | 11.3 / 6.2% | 12 |
| Go-Ahead | 5 to 10 | B | 41,392 | 182 / 126 | 109 / 75 | 19.6 / 11.1% | 10 |
| Go-Ahead | 10 to 20 | A | 79,777 | 213 / 182 | 138 / 121 | 23.5 / 19.3% | 14 |
| Go-Ahead | 20 to 30 | A | 33,765 | 229 / 198 | 166 / 148 | 29.6 / 25.4% | 6 |
| Go-Ahead | 0 to 5 overdue | B | 21,396 | 176 / 101 | 78 / 43 | 7.1 / 5.2% | 10 |
| Go-Ahead | over 5 overdue | A | 14,323 | 181 / 104 | 80 / 52 | 6.7 / 5.4% | 9 |
| Waterford | 0 to 5 | A | 4,539 | 86 / 72 | 52 / 44 | 2.0 / 3.0% | 0 |

Across all routes, replacing all 3,422,618 carried delays with A lowered
mean error from 263 to 154 s but increased the share over two minutes
late from 9.5% to 9.8%. B gave 139 s and 14.8%. Keep the 1,382,810
direct reports (8.2% too late against A 8.3% and B 12.4%). For the 6,077
current NONE checks both GPS methods were more often two minutes late
than the timetable in every future band. For instance, within five minutes
the shares were 2.1% by timetable, 3.7% by A and 6.7% by B. Keep the
123,472 checks without a current trip out of #191. No rule qualified
30 to 60 minutes ahead.

### Coverage and shared errors

Of 2,165,870 distinct fixes, both matchers placed 1,965,996. They differed
by more than 30 m on 69 (0.0035% of jointly placed fixes). Only the
retrospective matcher placed 14,735 and only the live one 1,997.
Neither placed 183,142. Of 1,185,403 vehicle checks, 127,520 failed
projection and 816,833 passed all position filters with the initial
180 s limit. Of 10,458,213 candidate stop checks, 6,560,910 (62.7%)
had usable labels. The 30 s age cap left 4,934,977 (47.2%). All five
test days had zero duplicate resolved trip polls.

Across all sources, 49,742 of 614,469 calls up to five minutes overdue
had already passed by interpolation (8.1%, possible count 4 to 248,085).
Beyond five minutes, 19,881 of 270,756 had passed (7.3%, 12 to 95,180).
On the frozen choices those counts were 4,079 of 67,012 and 1,387 of
31,221. Never promise that a rider can still catch the bus.

Requiring the entire bracket after the check left 555,316 selected
comparisons. The gain was 88.4 s. On the 177,877 with a direct NTA
report before the pass, the gain was 54.6 s against GPS and 50.7 s against
the report. Restricting the NTA change to before the lower bound gave
130,554 pairs and 50.3 versus 45.8 s. The 3.9 to 4.5 s gap is a check
on agreement, not a bound on bias. The feeds can share the same wrong
assignment. The most influential 34,317 bad pairs (5.64%) could erase the
whole gain. Worst remaining gain with 1%, 5% or 10% wrong was 56.0, 5.5
or -29.3 s. We do not know the actual rate.

### Proposed API rule

Keep #191's sources and add POSITION, shown as “worked out from its
position”. Only replace CARRIED_FORWARD for an interior arrival on a
current scheduled trip. Require a fresh trip feed, one scheduled vehicle
on that version, service date, route and trip, a source time no more than
30 s old at display, a valid forward match and a downstream target.
Use the company, route short name and band in the 203 passing rows of
`test_candidates.csv` (111 routes). Keep the original estimate elsewhere.
Do not infer boarding times, termini, layovers, weekends or holidays.
The 522,609 checks in those rows helped select them. Validate again on
fresh days before release, particularly the longer Go-Ahead bands.

At timetable import project stops onto shapes once per pattern. At each
vehicle poll keep the last accepted source time and distance per vehicle
and trip, plus the latest matched segment and raw delay. A needs no
historical lookup (171 choices). For B (32 choices on 13 Go-Ahead routes),
store the residual median in seconds and count by level and keys above.
Refresh after each complete weekday from earlier accepted crossings.
On 18 December, using 16 earlier days, retaining all pairs and hours on
those routes required 33,718 hourly pairs, 15,567 pairs, 172 route and
direction bands and 7 company bands. That is 49,464 rows, about 0.8 MB
at 16 bytes per packed entry before index and key storage. Retain all
Go-Ahead routes for the company fallback when computing medians.

Batch the displayed trips in one indexed lookup by version, date and trip,
then use at most four in-memory lookups per B arrival. With #191's limit
of twelve that is at most twelve position results and 48 median probes.
Keep history scans and shape matching off the request path. This is a cost
estimate, not a measured query plan. No production query, collector, schema
or API change was part of this study.

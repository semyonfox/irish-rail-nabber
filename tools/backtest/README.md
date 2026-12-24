# Arrival ranges

Run from the repo root with Python 3.11+ and NumPy. Keep the exports and results private.

```sh
data=~/.local/share/traein-20261224
python3 tools/backtest/arrival_range.py "$data/calls" \
  --start 2026-10-01 --validation 2026-11-16 --test 2026-12-01 --end 2026-12-23 \
  --json "$data/arrival-range.json" > "$data/arrival-range.txt"
```

Each split starts on the given date. The end is inclusive. Check `dates` and
`rows_by_type` for gaps. Supply one headerless `YYYY-MM-DD.csv.gz` per service
date, with columns in this order.

```text
train_code,location_order,location_code,location_type,scheduled_arrival,scheduled_departure,expected_arrival,expected_departure,actual_arrival,actual_departure,auto_arrival,fetched_at
```

## Replay

At the first stored departure from X, apply every change in that UTC fetch.
Predict each stop beyond the furthest recorded movement with a timetable
and an Irish Rail estimate. Group by train code initial and ordered endpoints
known then, e.g. `A CORK>HSTON`. Minutes ahead run from fetch to scheduled
arrival. Under ten includes overdue calls. Use the 04:00 Dublin cut-off for
both predictions and final observations, wrapping delays per ADR-0005.

Keep timing points (`T`) in the export. Without them the last automatic
passing may be invisible. Reject non-positive runs, arrivals before an
automatic movement and adjacent run errors over an hour. Only AutoArrival
is available to flag automatic calls. Missing and invalid counts are per
prediction. Results describe recorded arrivals only.

## Reading the result

Fit on automatic arrivals. Compare the change from X's delay and the error
in Irish Rail's estimate. Each table stores the empirical distribution by
group. Try station pairs alone, with train code or with delay band, and
directional services by distance and delay, optionally split by four-hour
period and weekday/Saturday/Sunday. Delay bands start at 0, 2 and 5 minutes
with a separate early band. Below 30 examples fall back to distance and
delay band, then all trains. Validation MAE picks each grouping and one overall winner. Refit on
training and validation together and freeze before test.

`test.lines` gives the verdict. Require 500 automatic examples on 10 dates,
75–88% coverage between the 10th and 90th percentiles and a positive lower
95% bound for MAE saved by the median against the better baseline. Resample
whole dates 2,000 times and reselect the better baseline in each draw.
`without_dec_21_23` repeats scoring only.

Errors, gains and widths are seconds. Shares are fractions. Calibration
compares the winner's predicted and observed shares arriving by schedule,
five or ten minutes later, pooling only deadlines still ahead at the fetch.
Check manual results separately before trusting a terminal forecast.

## Disruption study

The offline study uses the same exports, snapshots and outcome checks. Keep
the input, caches and CSV files outside the checkout. Supply the earlier
exports in `early/`, October onwards in `full/` and the private rail notices
in `dis/rail_service_alerts.jsonl.gz`. The daily cache stores forecast inputs
as they appeared, first automatic passings and separate final outcomes.
Dates are service dates in Dublin. End dates below are exclusive.

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
data=~/.local/share/traein-20261224
out="$data/dis"
cd tools/backtest
python3 disruption_days.py "$data" 2026-06-03 2026-12-24
python3 disruption.py "$data" --end 2026-12-24
python3 disruption_tables.py "$out"
python3 disruption_score.py "$out" develop a
python3 disruption_score.py "$out" test a
python3 disruption_score.py "$out" seen a
```

The chronological pass writes each day's scores before adding that day's
history. Allow 28 days for directional medians and 60 for train history.
Exclude dates with at least 30 minutes without a movement change between
06:00 and 23:00. This detects possible outages without poll logs.

A stretch runs from departure to arrival at the next booked call. Timing
points can start forecasts but rarely appear in advance. Keep express and
local pairs separate. The single-track list is a corridor approximation.
Only include a train ahead when it has already cleared a future stretch by
the subject's reported movement. Use the other direction only to identify
trouble on single track. The return proxy checks movement order and a
unique arrival 4 to 45 minutes before departure at the same terminal with
reversed endpoints and matching code initial. Platforms and vehicle IDs
are unavailable.

The service gate, ranks and widening reproduce the live history model.
The primary population is eligible published ranges. The ungated population
shows the effect of selection. The first-report comparison uses recent
origins and the initial automatic reading for the same scored stops.
Horizons use time to scheduled arrival. Promise rates use future deadlines
at the feed estimate and five and ten minutes later. Irish Rail supplies
only a point. Intervals use 2,000 whole-day draws for forecasts and
whole-event draws for propagation.

### Frozen corrections and warnings

```sh
python3 disruption_score.py "$out" develop b
python3 disruption_score.py "$out" test b
python3 disruption_score.py "$out" seen b
```

Development writes `rail-frozen.json`. Each correction shifts the distribution
using one signal. Choose the largest reduction in disrupted mean absolute
error after deducting any deterioration in normal error. The warning uses
the lowest threshold firing on at most 5% of normal-day predictions in
development, with the highest threshold as fallback. Keep the frozen file
for subsequent runs. For new dates, extend the daily cache and chronological
pass and use `future` for dates from 25 December. The 24th is outside the
evaluation splits. Notice matching only reads the event table after replay.

After all three frozen runs, use `python3 disruption_warnings.py "$out"` to
break down withdrawals by time to the rider's stop. The script checks
counts against the original warning tables. It leaves dates without a
same-type baseline out of normal-day firing rates. The original warning
tables count those dates as normal. The extra-ahead row counts warnings
that the train's own delay would miss.

The separate notice comparison starts with the first observed notice.
It requires an unedited delay, disruption or works notice naming a stop
from the current position through the target, inside its recorded validity
window and within an hour of first observation. Revisions are known only
in retrospect. This comparison cannot establish performance in live use.

### Post-test policy comparisons

Run `python3 disruption_policy.py "$out"` after the frozen runs. This uses
saved forecasts to compare withdrawing both positive verdicts during
trouble, withdrawing only Probably and downgrading Very likely, and
applying the selected train-ahead correction before withdrawing. The
trigger was defined before the test. These policy comparisons were
requested afterwards. Prospective evaluation starts on 25 December.

- `rail-policies.csv` gives counts and whole-date intervals. For the
  downgrade option, use the Probably row for withdrawals and the
  Very likely row for downgrades. The corrected rule uses corrected
  verdicts in both numerator and denominator.
- `rail-downgrade.csv` compares the downgraded group with ordinary
  Probably verdicts on predictions without trouble at the same horizon.
- `rail-shifts.csv` counts absolute changes to the point estimate.
- `notice_at_fetch` uses only first observation and location codes from
  the notice key. It includes all categories for the next hour, even
  if subsequently withdrawn. This descriptive comparison avoids using
  the later revision count, validity window or edited content.

### Fixed follow-up checks

The follow-up comparison was requested after opening the historical test.
Use the saved score arrays and the original exports. Run one step at a time
from this directory. The missing-label audit also needs the daily cache.

```sh
python3 disruption_missing.py "$data"
python3 disruption_compare.py "$out"
```

The first command reconstructs only eligibility and live trouble for
unscored stops, checks counts against the daily audit, and looks for
later observations in the raw exports. These are signs of progress,
not substitutes for a valid label. The second compares the original
two-train trigger, ahead alone at three and five minutes, and the union
of trouble with ahead at three. It also gives each train one vote per
service date, event and horizon and standardises normal promise rates
to the disrupted horizon mix.

For the prospective check, supply daily exports in `full/` from 24 December
2026 through 24 March 2027, alongside the original study files and
`dis/rail-fixed-warnings.csv`. The bridge date updates history only.
After the final service closes, run this once from the same directory.

```sh
python3 disruption_prospective.py "$data"
```

A shorter run with `--through YYYY-MM-DD` is descriptive. Outputs go
under `dis/prospective-YYYY-MM-DD/`. Use an unused output path. The
command retains original arrays, restores the rolling history and
produces separate future scores and a decision file. It cannot change
production settings.

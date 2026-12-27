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

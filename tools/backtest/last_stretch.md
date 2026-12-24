# Last stretch study

## Definitions

One journey is one train code on a Dublin service date, with an observed
destination row (D). Count a missing final when the last version before
04:00 next day lacks an actual arrival. Count trains showing no movement
separately. This is coverage of the exports, not a census of completed trips.
Use 3 June to 15 October 2026 for development, 16 October to 30 November
once for testing and 1 to 23 December as already seen. No learning across
the split. Keep raw records, fitted tables and results outside git.

Read the last state per location order at each UTC fetch, applying the entire
batch before predicting. Ignore arrival at origin and departure at destination.
Use the departure, or the arrival for a passing point with no departure.
Wrap clock differences to ±12 hours. Distinguish Park West (CHORC or PWESF)
from other last points. Separate the last point known in hindsight from the
point a rider can see.

The initial development replay found that timing points can first appear
when passed, so the penultimate listed point changes. Use CHORC or PWESF
at Heuston. For other destinations use the most common last movement in
3 June to 15 July for this destination and train code, falling back to
code initial then destination at fewer than five journeys with movement.
Require that point to be the furthest known at the fetch. Ignore movements
over one minute in the future. Never require eventual silence or a future
arrival for eligibility. Exclude changed destinations from matching and
count them in the extraction log.

Treat AutoArrival true as automatic, false as non-automatic (possibly entered
by hand), blank as unknown. Do not infer AutoDepart from it. Check exact
minute and five-minute rounding, schedule matches, collection lag, order and
running time. Flag non-positive runs and deviations over one hour from the
working run, keeping them in the audit. Compare recorded and missing trains
by hour, service (code initial and origin), day type and last known delay.
A held-out score measures agreement with the recorded time, conditional
on recording. It cannot establish when a train without a label arrived.

At the first fetch showing the point and at 2, 5, 10, 15 and 20 minutes
after that fetch, use only changes available then. Stop on a later movement
or a reported final. A silent train may already be in. Keep past predictions
in scoring. Compare the latest Irish Rail expected arrival, working arrival
plus the observed delay and last movement plus historical median duration.
Use central empirical 10th to 90th percentiles for an 80% interval. Score
paired rows by median absolute error, signed median (prediction minus actual),
shares within two and five minutes inclusive, coverage and width. Evaluate
automatic and non-automatic evidence separately. Only consider showing
a learned time for a point, destination and age with a repeatable reduction
in mean absolute error against both simpler sources on whole held-out days.

For punctuality, compare rates at five minutes late or more with worst and
best cases for missing outcomes. Consider estimates separately from facts.

## Scoring rules fixed on development dates

Predict duration by destination and point, first matching service and
delay band, then service, then band, then just the pair. Require 30 usable
runs at each level, with the same age and still no subsequent report.
Use bands below zero, 0 to under 2, 2 to under 5, 5 to under 10 and 10+
minutes. Fit on all usable records, as the eventual flag is unknown live.
Use June to August for the initial fit and September to 15 October for
development checks. Freeze the final fit on the whole development period.

For a release candidate require 500 matched examples on 10 dates, central
coverage of 75 to 88%, and positive savings against the better baseline
at the lower end of a 95% interval. Resample whole dates 2,000 times and
reselect the better baseline per draw. Check the same direction of gain
in development. A numerical pass is insufficient without credible,
representative labels. Never show a past forecast as an imminent arrival.

## Reproduce privately

Use Python 3.11+, NumPy and pandas 2.3. Supply the headerless gzipped daily
movement CSVs in early (June to September) and full (October to December).
The columns follow arrival_replay.py from the arrival-range branch at
023621c. Each CSV has no header and uses this column order.

```text
train_code,location_order,location_code,location_type,scheduled_arrival,scheduled_departure,expected_arrival,expected_departure,actual_arrival,actual_departure,auto_arrival,fetched_at
```

Keep timing points. The optional departure export uses
auto_departure.sql with psql variable day set to the ISO date. Match on
train, order, station and UTC fetch truncated to the same whole second.
Only the departure audit needs this file. Omit --sidecar if unavailable.

Run the commands below from tools/backtest. Use an empty directory outside
the checkout for work. Supply one YYYY-MM-DD.csv.gz per day in each input
directory. Without --history the first pass stops on 15 July and only its
last-point counts are used. Keep test sealed until development is complete.

```sh
python last_calls.py "$data" dev "$work/approaches.csv"
for split in dev test seen
do
  python last_calls.py "$data" "$split" "$work/$split.csv" \
    --history "$work/approaches.csv" --sidecar "$data/dep"
  python last_stretch.py "$work" "$split"
done
```

All durations and errors are seconds. Shares are fractions. In each output
folder, destinations and truth-* describe all journeys. Runs and runs-*
describe the live trigger. Park-* combines the two Park West codes. The
departure file uses the final version of the last point for auditing only.
A blank departure flag at the trigger can mean a passing with only an
arrival so far. The collector converts absent XML flags to false, so a
false flag cannot prove human entry.

Previous means the most recent other recorded arrival in the past 30
minutes, already fetched. Waiting counts origins due out in the past
15 minutes without a recorded departure at the fetch. Neither establishes
platform occupancy. Age is time since first seeing this location report.
Use later corrections at that point, including a departure after a passing
arrival. A fresh estimate from Irish Rail does not restart this clock.

The scores file compares the three sources on identical cases, separately
by pair and age. See availability for losses and baselines for cases with
no usable history. Already is the fraction whose recorded arrival had
passed. Past is the fraction whose historical prediction had passed.
Punctuality compares a point estimate with a five-minute late threshold.
It deliberately leaves missing actuals blank.

Because coverage fell sharply after June, dev/june also checks 17 to 30
June against 3 to 16 June for Heuston only. This exploratory comparison
uses the fixed Park West codes. It does not replace the test. The
park-unchanged-clock file checks the subset whose movement clock still
agrees with the initial fetch. Min and max late assume every missing
arrival was on time or every one was late and all those trains ran.

## New Heuston dates

The original December export contains an empty 13 December file. The
already-seen summary covers 22 dates. No missing date is accepted in
development, test or the prospective check.

Save the fitted Park West tables privately once. The check command reads
new daily files directly from the calls directory and requires a fresh
output directory. No development data or station lookup is needed at
check time. The optional departure audit is independent of the forecast.

```sh
python heuston.py freeze "$work" "$work/heuston.json"
python heuston.py check "$work/heuston.json" "$sha256" "$calls" 2026-12-28 2027-02-07 "$work/prospective"
```

Use the digest printed when freezing. Do not derive it again from the
file being checked. Keep the 04:00 cut-off for comparability. Reconcile
later arrivals separately to measure censoring, especially on late trains.

Fix the next decision before looking at new days. Check 42 whole service
dates once. Assess each code and age separately. Require at least 500
paired arrivals on 28 distinct dates, at least 70% of live triggers paired,
and no difference over ten percentage points between checked and all
triggers in the mix of services, scheduled hours or delay bands. Require
the gain and coverage checks above, plus at least 80% within two minutes
and 95% within five. Keep past predictions out of the UI. A failure or
insufficient evidence means no release for that point and age. These are
operating criteria, not evidence that manual clocks equal platform times.

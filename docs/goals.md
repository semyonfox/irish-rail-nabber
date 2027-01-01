# Goals
Aim: People taking trains and buses in Ireland can open Traein, find theirs and see how late it will be, in words they can trust.

Semyon confirmed the numbered goals and their targets on 2026-12-30. The aim, the non-goals and any subsystem target not marked confirmed are still proposals. Agents only update `Now`. Commands are read-only. Run them from the repo root.

## G1. Someone can find their train and see how late it will be without help
Metric: tries out of 10 where the right train and its expected lateness are on screen within 15 seconds of opening Traein
Measure: manual: Semyon on his own phone, five trains and five buses, after each redesign and then monthly
Now: not measured, needs Semyon (2026-12-28)
Target: 9 of 10 by 2027-01-31
Guardrail: nothing shown is wrong, and an unknown counts as unknown

## G2. "In time" means in time
Metric: biggest gap between the stated chance and what happened, in points, wherever Traein says "in time"
Measure: manual: rescore on January service days that were never used for tuning, from a private export of stored calls, once in January and then each quarter. Ask Semyon before each export
Now: waiting, needs January days and a database export (2026-12-28)
Target: 2 points or less by 2027-01-31
Guardrail: share of checks where Traein says "in time" does not fall by more than 5 points

## G3. Live information is live
Metric: feeds that are stale when checked
Measure: `curl -sS -m 20 -H 'Content-Type: application/json' -d '{"query":"{ railFeedStatus { stale } busRealtimeStatus { isLive } }"}' https://traein.semyon.ie/graphql | jq -r '.data | "\([.railFeedStatus[]|select(.stale)]|length) of \(.railFeedStatus|length) rail feeds stale, buses live: \(.busRealtimeStatus.isLive)"'`
Now: 1 good daily check in a row, 0 of 5 rail feeds stale, buses live: true (2027-01-01). The daily results are described in [deployment.md](deployment.md#daily-goal-check)
Target: 0 stale and buses live on 30 daily checks in a row by 2027-01-31
Guardrail: no source's request limit is exceeded

## G4. The history has no holes
Metric: hours with bus delay data in the last 72. A full window reads 72 or 73, because the first and last hours are partial
Measure: `curl -sS -m 25 -H 'Content-Type: application/json' -d '{"query":"{ busDelayHistory(hours:72) { bucket } }"}' https://traein.semyon.ie/graphql | jq -r '[.data.busDelayHistory[].bucket[0:13]] | unique | "\(length) of 72 hours, first \(first), last \(last)"'`
Now: 1 day without a missing hour, 2026-12-31, from the daily check. The command reads 70 of 72 hours, first 2026-12-29T09, last 2027-01-01T08 (2027-01-01). 18:00 and 19:00 UTC on 30 December are missing because the server was switched off from about 17:54 to 20:27. Christmas Day has gaps because the NTA feed listed no buses
Target: no missing hour while buses are running, for 30 days by 2027-01-31
Guardrail: stored rows are not changed to fill a hole

## G5. The first page is light enough for a phone on the move
Metric: compressed kB of the homepage and the scripts and styles it links, not counting what loads later
Measure: `u=https://traein.semyon.ie; { echo /; curl -s $u/ | grep -oE '/assets/[^"]+\.(js|css)'; } | sort -u | while read -r p; do curl -s -o /dev/null -H 'Accept-Encoding: gzip' -w '%{size_download}\n' "$u$p"; done | awk '{s+=$1} END {printf "%.0f kB\n", s/1000}'`
Now: 183 kB (2027-01-01). The dashboard build fails above 200 kB
Target: stay at or under 200 kB through 2027-03-31
Guardrail: G1 does not get worse

## Subsystems

### daemon.py and rail/
Serves: G2, G3, G4
Metric: share of a day's trains with no final arrival stored two days later
Measure: manual: a read-only count on the production database, weekly
Now: waiting, needs database access (2026-12-28)
Target: 5% or less, leaving out shuttles that report no times, by 2027-01-31

### bus_daemon.py and bus/
Serves: G3, G4
Metric, Measure, Now and Target: same as G4

### api/
Serves: G1, G3
Metric: seconds for the public feed status query, middle of five
Measure: `for i in 1 2 3 4 5; do curl -s -o /dev/null -w '%{time_total}\n' -H 'Content-Type: application/json' -d '{"query":"{ railFeedStatus { stale } }"}' https://traein.semyon.ie/graphql; done | sort -n | sed -n 3p`
Now: 0.246 (2026-12-30)
Target: under 0.5 through 2027-03-31

### dashboard/
Serves: G1, G5
Metric, Measure, Now and Target: same as G5

### mobile/
Serves: G1
Metric: G1 on a real phone with the released app
Measure: manual: Semyon, with each app release
Now: not measured, a redesign is in progress (2026-12-28)
Target: 9 of 10 by 2027-01-31

### CI and Jenkins
Serves: all, by getting fixes live
Metric: share of the last 40 CI runs on main that passed
Measure: `gh run list --workflow ci.yml --branch main --limit 40 --json conclusion --jq '"\([.[]|select(.conclusion=="success")]|length) of \(length)"'`
Now: 34 of 40 (2026-12-30)
Target: 38 of 40 by 2027-02-28

### Rail assistant, plans and billing, Insights and context data
Parked on 2026-12-30. Fixes only until the goals above are met.

## Non-goals

- An all-in-one journey planner. TFI Live and similar apps already do that.
- A public promise of uptime or pricing. The README calls this a portfolio system.
- Second-by-second updates for their own sake. Semyon, 2026-11-08: "I don't need the updates constantly!"

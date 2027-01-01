# Trips with one change

Off by default. `ONE_CHANGE_TRIPS_ENABLED=true` on the API adds bus to bus journeys with one change to `busTrip.changes`, and My trip shows them beside the direct buses. Production reads its settings from `stack.yaml` in `server-stacks`, so the variable has to be listed there too. With the switch off the list is empty and nothing extra runs.

You change at the same stop or walk up to 250 m in a straight line. We allow a second a metre plus two minutes. The wait is at most 60 minutes. Real walks are longer than a straight line, so the page says "about".

| Shown | Meaning |
| --- | --- |
| Fine | at least seven minutes to spare after the change |
| Tight | enough time to walk, but less than seven minutes to spare |
| May miss it | the second bus may leave before you can reach it |
| Not known | the extra time depends on an estimate carried from an earlier stop |

The badge beside the change stop only describes the time between buses. It says nothing about getting to the first stop. The source appears below the time allowance. Each bus uses a fresh estimate if there is one, otherwise the timetable. The page names both sources if they differ. NTA often sends a delay of zero for buses it isn't following. Like direct buses, we ignore that unless the bus is tracked or the estimate comes from its position. If the feed goes stale, the times and the verdict switch to the timetable together. We don't know whether a bus will wait.

## Checking against GPS

We rescored the same 35,325 changes returned at 43 moments on eight days in November and December 2026. Keeping the original search results lets us compare the labels on the same journeys. It doesn't test how the new ranking changes which three appear. The old five-minute rule gave a verdict on 193 changes. With seven minutes and the timetable fallback, 34,730 got a verdict (98.3%). The remaining 595 depended on an estimate from an earlier stop.

We could estimate both buses' times from GPS for 14,979 changes. The counts below show when the second bus left late enough to walk between stops at one metre a second. They don't tell us whether anyone boarded.

| Times at the change | Fine | Tight | May miss it |
| --- | --- | --- | --- |
| Both live | 8 of 8 | 51 of 63 | 16 of 38 |
| One live, one scheduled | 42 of 44 | 717 of 991 | 204 of 505 |
| Both scheduled | 3,592 of 3,857 | 6,848 of 9,190 | none shown |

Only eight live Fine changes could be checked. The timetable figure is 93.1% for Fine and 74.5% for Tight. Buses with no usable GPS may never have run. These figures describe the sample, not the chance of catching a particular bus.

The original replay put 85% of changes with five to seven spare minutes within reach, against 91% with seven to ten. That's why Fine starts at seven. Of 543 changes we warned about, 220 were still within reach, so the warning leaves room for the first bus to catch up or the second to run late.

## Which journeys

The search covers buses leaving in the next 90 minutes and arriving within 12 hours, on days the calendar says they run. It keeps the four earliest arrivals for each first bus and looks up live times for at most 60 pairs. Cancelled buses and skipped stops drop out. So does any journey that a direct bus, or another change that is at least as safe, matches or beats on both leaving and arriving. The direct buses compared go past the six on the page. A change onto a direct bus that hasn't left the first stop yet drops out too. Up to three are shown, with “May miss it” last. If there is one such warning, it keeps one of the three places.

A pair has to work by the timetable to be found. If the second bus is so late that you could now catch it, we don't notice.

Changes to and from trains aren't covered yet.

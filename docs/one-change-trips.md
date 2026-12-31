# Trips with one change

Off by default. `ONE_CHANGE_TRIPS_ENABLED=true` on the API adds bus to bus journeys with one change to `busTrip.changes`, and My trip shows them beside the direct buses. Production reads its settings from `stack.yaml` in `server-stacks`, so the variable has to be listed there too. With the switch off the list is empty and nothing extra runs.

You change at the same stop or walk up to 250 m in a straight line. We allow a second a metre plus two minutes. The wait is at most 60 minutes. Real walks are longer than a straight line, so the page says "about".

| Shown | Meaning |
| --- | --- |
| Fine | at least seven minutes to spare, on live times for both buses |
| Tight | under seven minutes to spare |
| Missed | the second bus is expected to leave before you could walk to it |
| Not known | a leg has no live time, its live time is old, or the only good news is an estimate from an earlier stop |

NTA often sends a delay of zero for buses it isn't following, so a zero counts as no live time, the same as for direct buses. Nothing here says a bus will wait. We don't know that.

The seven minutes comes from replaying the search over eight recorded days in November and December 2026, using only what the collector had seen at each moment. GPS positions then showed whether the second bus left after you could have walked to it. That could be checked for 14,979 of the 35,325 changes.

| Spare minutes shown | Really made |
| --- | --- |
| 0 to 3 | 69% |
| 3 to 5 | 80% |
| 5 to 7 | 85% |
| 7 to 10 | 91% |
| 10 to 15 | 94% |

Taking everything at or above a limit, 87% were made at 3 minutes, 91% at 5, 93% at 7 and 95% at 10. The rest of the changes had a bus with no usable GPS, and some of those buses may never have run, so the real figures could be lower.

The replay also found two weak spots:

- Not known covered 99.5% of the changes. In almost all of them, at least one bus had no prediction or one of exactly zero.
- 41% of the changes that looked missed, by the times shown, were made anyway. The first bus caught up, or the second ran late too.

## Which journeys

The search covers buses leaving in the next 90 minutes and arriving within 12 hours, on days the calendar says they run. It keeps the four earliest arrivals for each first bus and looks up live times for at most 60 pairs. Cancelled buses and skipped stops drop out. So does any journey that a direct bus, or another change that is at least as safe, matches or beats on both leaving and arriving. Up to three are shown, with missed ones last. If there is a missed one, it keeps one of the three places.

A pair has to work by the timetable to be found. If the second bus is so late that you could now catch it, we don't notice.

Changes to and from trains aren't covered yet.

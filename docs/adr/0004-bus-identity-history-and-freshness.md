# ADR-0004. Bus identity, history and freshness

## Identify trips by timetable and service date

NTA's realtime entity IDs are feed positions and can change on each poll. Using
them in change hashes made around three quarters of archive writes repeat the
previous state. Prefer the trip ID with its service date or start time for
identity. A bare ID can be reused by an added trip. NTA also supplies added
trips with no trip ID, where the collector has only the entity ID to use.

The compacted archive stores the first eight bytes of the change hash as a
bigint. Random hex accounted for 71% of each stop-observation chunk and
compressed poorly. The compaction script uses the same expression as the
collector and recreates the policy from migration 014. The historical copy
keeps the first row of each repeated state by dated trip and stop sequence.
The old trip keys split a trip across polls, and a long interval between
observations breaks the comparison.

## Archive final trip predictions before expiry

A trip leaves the live projection 30 minutes after its last update. The feed
gives predictions, and the timetable provides the stop-to-stop running time.
Use the final available delay estimates to roll up each completed trip in the
same statement that removes it. Check the archive within the candidate batch's
time range so TimescaleDB excludes unrelated chunks.

NTA keeps stop IDs across daily static feeds, so group segment totals by stop
pair and keep the latest feed version for names and route lookup. Pass the
already-resolved route ID into forecast writes to avoid a second lookup in the
16-million-row trips index for every changed stop. If it is missing, recover
it from the timetable or skip the row, since the archive requires a route ID.

Record signed delay gains in a histogram alongside the sums. Outlier
prediction resets can pull the mean around, and the histogram lets readers
estimate a median. The outer buckets are below -300 s and above 300 s.

When NTA switches timetables, the frozen old version skips legs that the active
one still tracks. Apply that check after pairing stops so the old version can
contribute legs that the new feed cannot. Live boards use timetable bounds with
45 minutes of late allowance because buses can keep reporting their previous
trip while laying over or returning to the depot.

## Judge vehicle positions by their own age

Healthy trip updates can outlast a stalled vehicle feed. Use vehicle age for
map freshness even when the API reports other realtime data as live. The
collector alternates both feeds on one 61-second slot and gives alerts a slot
every ten minutes, leaving around 135 to 200 seconds between vehicle polls.
Mobile allows extra slack for phone clock drift.

The stop board receives a scheduled-time fallback when realtime time is
missing. GTFS can also send an on-time absolute time without a delay. With
the fields currently available to the mobile board, these cases look alike.

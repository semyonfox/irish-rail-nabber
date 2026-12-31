# ADR-0005. Rail feed health and station boards

A success with zero rows overnight is normal for the current-trains and
station-board feeds. Measure staleness from the most recent successful fetch.
Set feed-specific limits with FEED_STALE_SECONDS. Only record an alert as
announced once the webhook accepts it, so the next check retries a failed
delivery. Drop a pending stale alert if the feed recovers before delivery.

Read notices from the API behind the Irish Rail site. Its public web-client
key rotates, so fetch it from the homepage each time the client needs it.
Keep collected content private under the site's terms. RAIL_NOTICES=0 disables
the poller. Notices name corridor endpoints, so include all stops between them
on trains that actually ran through both on the affected day. Hourly rollups
put the query around one second where a four-week scan of station events took
over a minute.

Compare rail times of day within a 12-hour window either side of schedule, so
a train due at 23:58 and arriving at 00:03 is five minutes late. Use a doubled
percent sign for a modulo operator in parameterised psycopg queries. For the
mobile board, calculate countdowns from the Dublin clock and wrap to the
board window across midnight. The collector stores a row on change, so the
reported dueIn can be stale and is tied to arrivals.

The dashboard's service page counts real minutes when the clocks change between
now and the time shown. Bus times carry their offset. Train times don't, so the
page dates them from the train's own day, as My trip does. A stop before 06:00
timed earlier than the train's origin is on the next day. A time from 01:00 to
01:59 on the night the clocks go back could be either hour, and the page leaves
out its minutes.

Reject an hour gained between neighbouring stations as a bad reported actual.
A zero-second run also indicates a copied arrival, observed at Ashtown,
Pelletstown and Broombridge since June 2026. A copied arrival would count the
run from the previous station as dwell.

The API's live rail stream sends data every 15 seconds. The dashboard uses a
deadline for data events so a stalled producer falls back to polling even if
the connection still receives keepalive comments.

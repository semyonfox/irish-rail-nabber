# Trip alerts

[The API](api.md#saved-train-and-bus-alerts) ties rules to one device.
The client knows which trips are saved locally. The server checks station codes
or a direct bus journey on the active timetable and matches direct services only.

## Rollout

Apply migration 034 after 033. Configure both the API and the rail daemon.
The bus daemon writes the trip ID and service date on its next NTA poll.

- `TRIP_ALERTS` defaults to `off`. This still allows device deletion and hourly expiry.
  In `log` the daemon records decisions without making push requests.
  Only `send` contacts providers. A change of stage never replays old decisions.
- Set `TRIP_ALERTS_ALLOW` on the rail daemon to a comma-separated list of device
  UUIDs for a limited trial. Only the exact value `all` opens delivery to everyone.
  An unset, empty or malformed list blocks all sends.
  A trailing comma or mixing `all` with UUIDs invalidates the whole list.
- `TRIP_ALERTS_MAX_DEVICES` caps registrations on the API, initially at 5,000.
  The daily limits are 100 operations and 20 registration attempts per IP,
  and 30 operations per device. A device can have ten rules.
- Android push needs `FCM_KEY_FILE`, the path on the host to a Firebase service
  account key. Compose mounts it read-only into the rail daemon and tells the API
  only that it is set. Without it the app says alerts are not available.
- Browser push needs
  `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` and `VAPID_SUBJECT`. Use the uncompressed
  public key in unpadded base64url, a base64url private key accepted by py-vapid
  and a contact URI. Only the public key goes to the client.
- Use the existing `DATABASE_URL`, `API_RATE_LIMIT_IP_SALT`,
  `API_RATE_LIMIT_TRUSTED_PROXIES` and optional `FEED_STALE_SECONDS` settings.

The daemon checks once a minute. Rail predictions use recent station boards
and movements. A cancellation needs a recent observation. Buses need an NTA
trip update less than four minutes old, with a reported or carried-forward
delay or a cancellation. A vehicle seen beyond the boarding stop can veto
an alert. Its position never supplies the delay.

One device can get two delay notices per vehicle and service day. The second
needs another ten minutes of delay. A cancellation has a separate slot.
During quiet hours and the first five minutes after feed recovery or a long
gap in checks, the daemon records the reason for staying silent. This leaves
all remaining notices available. For example, a 07:30 train cancelled at
06:50 can trigger one notice at 07:00 if the cancellation is still reported.
Nothing is queued. Each check starts from current reports.

In `log` a proposed notice takes its number immediately so switching to
`send` cannot repeat it. In `send` only a committed claim takes a number.
The daemon checks the rule, feed, delay, departure and quiet hours again
before claiming. Only proposals from this check up to five minutes old
qualify. The next check discards unclaimed proposals, including those
blocked by the ten-minute pause or a changed prediction, before evaluating
live data again. Overlapping rules share the same limit.

A committed claim survives a restart. A crash can lose a notice.
One network, server or rate limit error permits one retry, at the first check
after the provider's `Retry-After`, or after 10 seconds (60 for a rate limit).
The retry reads the live delay again. If the provider accepted a request before
a timeout the retry can duplicate it, though on Android it replaces the first.
A Firebase rate limit also pauses new notices for the same time. A batch that would
exceed 200 attempts in ten minutes pauses delivery for ten minutes.

Push messages expire after ten minutes. Android notices go straight to
Firebase's HTTP v1 API on the `trip-alerts` channel, one request each. The key
signs a request to Google for an access token, which is reused for about an hour.
Both clients get `alertId`, `mode` (`rail` or `bus`), `from` and `to` in `data`,
which for Android is JSON inside `data.body`.
Browser JSON also contains `title` and `body`. Match the saved trip by mode
and endpoints when a person taps the notice.

Firebase's UNREGISTERED or browser push HTTP 404 or 410 removes the device.
Other refusals are logged by code and keep it.
Expiry removes devices after 90 days without a visit and records after 30 days.
Removing a device deletes its rules and clears both references in the decision log.

## Check the silent stage

Run with read access to the collector database. Supply one service date
or an inclusive range of up to 30 dates.

```sh
python -m rail.alert_audit 2026-12-01 2026-12-07
```

The CSV counts outcomes by day, mode and source. Each proposed notice gets
one outcome. Compare the predicted delay with the automatic rail departure
at the boarding stop, measured against its working schedule.

- `right` is within three minutes either way.
- `early` means the predicted departure was more than three minutes too early.
  `late` means more than three minutes too late.
- `cancelled_but_ran` means an automatic departure followed a cancellation.
- `unverified` means there is no automatic departure to check. This includes
  all bus notices. The NTA estimates cannot independently prove departure.
- `missed` counts a device once per train when a departure reached the
  threshold without a notice. A silent check must have run between 30 minutes
  before the scheduled departure and the actual departure. The rule must
  still exist and predate the trip. Edits and deletions limit this count.
  `no_report` means there was no matching decision.
- `quiet` and `recovery` count the last suppression per device and vehicle
  unless a later proposed notice superseded it. These counts require the
  device ID and exclude deleted devices. A deliberate suppression without
  a notice is excluded from `missed`.

The report cannot measure bus misses or confirm a cancellation from silence.

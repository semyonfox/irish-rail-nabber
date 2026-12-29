"""Share NTA's one request a minute between the realtime feeds."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from bus.common import UTC

# alerts take one slot of the shared one-request-a-minute token. notices are
# posted by hand, so ten minutes costs trip updates and vehicles very little
ALERTS_INTERVAL_SECONDS = 600
RATE_LIMIT_SAFETY_SECONDS = 1
STATIC_REFRESH_TIMES = (time(0, 15, tzinfo=UTC), time(10, tzinfo=UTC))


def next_static_refresh(now: datetime) -> datetime:
    today = now.astimezone(UTC).date()
    return min(
        due
        for day in (today, today + timedelta(days=1))
        for at in STATIC_REFRESH_TIMES
        if (due := datetime.combine(day, at)) > now
    )


async def reserve_realtime_request(
    pool: Any, interval_seconds: int, *, alerts_enabled: bool
) -> str | None:
    """Reserve the NTA token and choose the next realtime feed.

    The reservation happens before network I/O. If a process dies between
    the reservation and request, one poll is lost, but the shared API token
    still cannot exceed NTA's one-request-per-60-seconds ceiling.

    Feed choice comes from the latest completed request rather than state
    written beside the reservation. A crash can repeat the unrecorded feed
    on the next slot, which is safe and avoids adding scheduler schema.
    """

    reservation_seconds = interval_seconds + RATE_LIMIT_SAFETY_SECONDS
    async with pool.connection() as connection:
        async with connection.transaction():
            cursor = await connection.execute(
                """INSERT INTO fetch_schedules
                       (endpoint, interval_seconds, last_fetched, next_fetch,
                        enabled, updated_at)
                   VALUES (%s, %s, clock_timestamp(),
                           clock_timestamp() + (%s * INTERVAL '1 second'),
                           TRUE, clock_timestamp())
                   ON CONFLICT (endpoint) DO UPDATE SET
                       interval_seconds = EXCLUDED.interval_seconds,
                       last_fetched = EXCLUDED.last_fetched,
                       next_fetch = EXCLUDED.next_fetch,
                       updated_at = EXCLUDED.updated_at
                   WHERE fetch_schedules.enabled = TRUE
                     AND (fetch_schedules.next_fetch IS NULL
                          OR fetch_schedules.next_fetch <= clock_timestamp())
                   RETURNING last_fetched""",
                (
                    "nta_realtime",
                    interval_seconds,
                    reservation_seconds,
                ),
            )
            if await cursor.fetchone() is None:
                return None

            # one index probe per endpoint. IN (...) ORDER BY fetched_at
            # walks every row those endpoints have ever stored.
            latest_cursor = await connection.execute(
                """SELECT endpoint
                   FROM (
                       (SELECT endpoint, fetched_at, id
                          FROM fetch_history
                         WHERE endpoint = %s
                         ORDER BY fetched_at DESC, id DESC
                         LIMIT 1)
                       UNION ALL
                       (SELECT endpoint, fetched_at, id
                          FROM fetch_history
                         WHERE endpoint = %s
                         ORDER BY fetched_at DESC, id DESC
                         LIMIT 1)
                   ) latest
                   ORDER BY fetched_at DESC, id DESC
                   LIMIT 1""",
                ("nta_trip_updates", "nta_vehicles"),
            )
            latest = await latest_cursor.fetchone()
            if alerts_enabled:
                # failed attempts count too, so a broken alerts feed
                # can't take every slot from trip updates and vehicles
                alerts_cursor = await connection.execute(
                    """SELECT max(fetched_at) IS NULL
                              OR max(fetched_at) < NOW() - %s * INTERVAL '1 second'
                       FROM fetch_history
                       WHERE endpoint = %s""",
                    (ALERTS_INTERVAL_SECONDS, "nta_alerts"),
                )
                alerts_due = await alerts_cursor.fetchone()
                if alerts_due is not None and alerts_due[0]:
                    return "alerts"
            if latest is None or latest[0] == "nta_trip_updates":
                return "vehicles"
            return "trip_updates"

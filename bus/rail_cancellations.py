"""Reconcile rail cancellations from a complete NTA TripUpdates snapshot."""

from datetime import date, datetime

from bus.realtime import ParsedTripFreshness


def cancelled_trips(trips: tuple[ParsedTripFreshness, ...]) -> set[tuple[date, str]]:
    return {
        (trip.service_date, trip.trip_id)
        for trip in trips
        if trip.schedule_relationship == "CANCELED" and trip.service_date and trip.trip_id
    }


async def store_rail_cancellations(pool, trips: tuple[ParsedTripFreshness, ...], fetched_at: datetime):
    cancelled = cancelled_trips(trips)
    async with pool.connection() as conn:
        await conn.execute(
            """WITH cancelled AS MATERIALIZED (
                   SELECT service_date, trip_id
                   FROM unnest(%s::date[], %s::text[]) AS reported(service_date, trip_id)
                   WHERE EXISTS (
                       SELECT 1 FROM rail_timetable_calls c
                       WHERE c.service_date = reported.service_date AND c.trip_id = reported.trip_id
                   )
               ), withdrawn AS (
                   DELETE FROM rail_trip_cancellations old
                   WHERE NOT EXISTS (
                       SELECT 1 FROM cancelled c
                       WHERE c.service_date = old.service_date AND c.trip_id = old.trip_id
                   )
               )
               INSERT INTO rail_trip_cancellations (service_date, trip_id, first_seen, last_seen)
               SELECT service_date, trip_id, %s, %s FROM cancelled
               ON CONFLICT (service_date, trip_id) DO UPDATE SET last_seen = EXCLUDED.last_seen""",
            ([d for d, _ in cancelled], [t for _, t in cancelled], fetched_at, fetched_at),
        )

runs AS (
    SELECT leg.trip_id, leg.service_date, leg.boarding, leg.alighting, day.base,
           EXTRACT(EPOCH FROM leg.departure - day.base)::int AS departure,
           EXTRACT(EPOCH FROM leg.arrival - day.base)::int AS arrival,
           live.trip_instance_key, live.last_seen_at, COALESCE(live.cancelled, false) AS cancelled
    FROM legs leg
    CROSS JOIN LATERAL (
        SELECT (leg.service_date + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours' AS base
    ) day
    LEFT JOIN live USING (trip_id, service_date)
)

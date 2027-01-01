timetable AS (
    SELECT DISTINCT ON (c.trip_id, d.service_date)
           c.*, d.service_date,
           (d.service_date + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours' AS base
    FROM calls c
    JOIN bus_trips t ON t.feed_version_id = $1 AND t.trip_id = c.trip_id
    JOIN bus_service_dates d ON d.feed_version_id = $1 AND d.service_id = t.service_id
    WHERE $5::boolean AND d.service_date BETWEEN $6::date - 1 AND $6::date + 6
      AND (d.service_date + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours'
          + make_interval(secs => c.departure) >= $4::timestamptz
      AND NOT EXISTS (
          SELECT FROM live WHERE trip_id = c.trip_id AND service_date = d.service_date
      )
    ORDER BY c.trip_id, d.service_date, c.boarding
), runs AS MATERIALIZED (
    (SELECT t.*, NULL::text AS trip_instance_key, NULL::timestamptz AS last_seen_at, false AS cancelled
     FROM timetable t
     ORDER BY base + make_interval(secs => departure), trip_id LIMIT $7)
    UNION ALL
    SELECT c.*, l.service_date, l.base, l.trip_instance_key, l.last_seen_at, l.cancelled
    FROM calls c JOIN live l USING (trip_id)
)
SELECT route.agency_id, t.shape_id, r.trip_id, r.service_date, r.boarding, r.alighting, r.last_seen_at, r.cancelled,
       r.base + make_interval(secs => r.departure) AS departure,
       r.base + make_interval(secs => r.arrival) AS arrival,
       NULLIF(BTRIM(route.route_short_name), '') AS route_short_name,
       NULLIF(BTRIM(t.trip_headsign), '') AS headsign,
       agency.agency_name AS operator_name,
       origin.stop_name AS origin, destination.stop_name AS destination,
       COALESCE(updates.entries, '[]'::jsonb) AS updates
FROM runs r
JOIN bus_trips t ON t.feed_version_id = $1 AND t.trip_id = r.trip_id
JOIN bus_routes route ON route.feed_version_id = $1 AND route.route_id = t.route_id
LEFT JOIN bus_agencies agency ON agency.feed_version_id = $1 AND agency.agency_id = route.agency_id
CROSS JOIN LATERAL (
    SELECT stop_id FROM bus_timetable_stop_times
    WHERE feed_version_id = $1 AND trip_id = r.trip_id
    ORDER BY stop_sequence LIMIT 1
) first_call
JOIN bus_stops origin ON origin.feed_version_id = $1 AND origin.stop_id = first_call.stop_id
CROSS JOIN LATERAL (
    SELECT stop_id FROM bus_timetable_stop_times
    WHERE feed_version_id = $1 AND trip_id = r.trip_id
    ORDER BY stop_sequence DESC LIMIT 1
) last_call
JOIN bus_stops destination ON destination.feed_version_id = $1 AND destination.stop_id = last_call.stop_id

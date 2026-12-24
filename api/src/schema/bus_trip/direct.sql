WITH calls AS MATERIALIZED (
    SELECT DISTINCT ON (a.trip_id, a.stop_sequence)
           a.trip_id, a.stop_sequence AS boarding, b.stop_sequence AS alighting,
           COALESCE(a.departure_seconds, a.arrival_seconds) AS departure,
           COALESCE(b.arrival_seconds, b.departure_seconds) AS arrival
    FROM bus_stop_times a
    JOIN bus_stop_times b ON b.feed_version_id = $1 AND b.stop_id = $3
        AND b.trip_id = a.trip_id AND b.stop_sequence > a.stop_sequence
    WHERE a.feed_version_id = $1 AND a.stop_id = $2
      AND COALESCE(b.arrival_seconds, b.departure_seconds) >= COALESCE(a.departure_seconds, a.arrival_seconds)
    ORDER BY a.trip_id, a.stop_sequence, b.stop_sequence
), poll AS (
    SELECT MAX(last_seen_at) AS seen FROM bus_trip_update_freshness
    WHERE last_seen_at > COALESCE((
        SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
        WHERE endpoint = 'nta_trip_updates' AND status = 'success'
        ORDER BY fetched_at DESC OFFSET 1 LIMIT 1
    ), '-infinity'::timestamptz)
), live AS MATERIALIZED (
    SELECT DISTINCT ON (c.trip_id, day)
           c.trip_id, day AS service_date,
           (day + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours' AS base,
           f.trip_instance_key, f.last_seen_at,
           f.schedule_relationship <> 'SCHEDULED' AS cancelled
    FROM calls c
    CROSS JOIN LATERAL (
        SELECT COALESCE(departure_seconds, arrival_seconds) AS start_seconds
        FROM bus_stop_times
        WHERE feed_version_id = $1 AND trip_id = c.trip_id
        ORDER BY stop_sequence LIMIT 1
    ) first_call
    CROSS JOIN poll
    CROSS JOIN (VALUES (-1), (0), (1)) offsets(n)
    CROSS JOIN LATERAL (
        SELECT (poll.seen AT TIME ZONE 'Europe/Dublin')::date + n AS day
    ) dates
    CROSS JOIN LATERAL (VALUES (first_call.start_seconds), (NULL::int)) starts(seconds)
    JOIN LATERAL (
        SELECT trip_instance_key, last_seen_at, schedule_relationship
        FROM bus_trip_update_freshness
        WHERE feed_version_id = $1
        AND trip_instance_key = encode(sha256(convert_to(
            '{"service_date":"' || to_char(day, 'YYYY-MM-DD') ||
            '","start_time":' || COALESCE(starts.seconds::text, 'null') ||
            ',"trip_id":' || to_json(c.trip_id)::text || '}', 'UTF8')), 'hex')
        LIMIT 1
    ) f ON f.last_seen_at = poll.seen
    WHERE f.schedule_relationship IN ('SCHEDULED', 'CANCELED', 'CANCELLED', 'DELETED')
    ORDER BY c.trip_id, day, cancelled DESC, starts.seconds NULLS LAST
), timetable AS (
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
SELECT r.trip_id, r.service_date, r.boarding, r.alighting, r.last_seen_at, r.cancelled,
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
    SELECT stop_id FROM bus_stop_times
    WHERE feed_version_id = $1 AND trip_id = r.trip_id
    ORDER BY stop_sequence LIMIT 1
) first_call
JOIN bus_stops origin ON origin.feed_version_id = $1 AND origin.stop_id = first_call.stop_id
CROSS JOIN LATERAL (
    SELECT stop_id FROM bus_stop_times
    WHERE feed_version_id = $1 AND trip_id = r.trip_id
    ORDER BY stop_sequence DESC LIMIT 1
) last_call
JOIN bus_stops destination ON destination.feed_version_id = $1 AND destination.stop_id = last_call.stop_id
CROSS JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object(
        'sequence', s.stop_sequence, 'relationship', l.schedule_relationship,
        'arrival', COALESCE(EXTRACT(EPOCH FROM l.arrival_time - r.base)::bigint
            - COALESCE(s.arrival_seconds, s.departure_seconds), l.arrival_delay_seconds),
        'departure', COALESCE(EXTRACT(EPOCH FROM l.departure_time - r.base)::bigint
            - COALESCE(s.departure_seconds, s.arrival_seconds), l.departure_delay_seconds)
    ) ORDER BY s.stop_sequence DESC, l.fetched_at DESC) AS entries
    FROM bus_stop_live l
    JOIN LATERAL (
        SELECT stop_sequence, arrival_seconds, departure_seconds, COUNT(*) OVER () AS matches
        FROM bus_stop_times
        WHERE feed_version_id = $1 AND trip_id = r.trip_id AND stop_id = l.stop_id
          AND (l.stop_sequence IS NULL OR stop_sequence = l.stop_sequence)
    ) s ON s.matches = 1 AND s.stop_sequence <= r.alighting
    WHERE l.feed_version_id = $1 AND l.trip_instance_key = r.trip_instance_key
      AND NOT r.cancelled
) updates

runs AS (
    SELECT t.trip_id, t.route_id, t.shape_id, t.trip_headsign, l.trip_instance_key, l.last_seen_at,
           COALESCE(l.cancelled, false) AS cancelled,
           ($3::date + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours' AS base
    FROM bus_trips t
    LEFT JOIN live l ON l.trip_id = t.trip_id AND l.service_date = $3
    WHERE t.feed_version_id = $1 AND t.trip_id = $2
      AND (l.trip_instance_key IS NOT NULL OR EXISTS (
          SELECT FROM bus_service_dates d WHERE d.feed_version_id = $1
            AND d.service_id = t.service_id AND d.service_date = $3
      ))
)
SELECT route.agency_id, r.shape_id, r.last_seen_at, r.cancelled, r.base,
       (SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
        WHERE endpoint = 'nta_trip_updates' AND status = 'success'
        ORDER BY fetched_at DESC LIMIT 1) AS live_updated_at,
       NULLIF(BTRIM(route.route_short_name), '') AS route_short_name,
       NULLIF(BTRIM(r.trip_headsign), '') AS headsign,
       agency.agency_name AS operator_name, stops.entries AS stops,
       COALESCE(updates.entries, '[]'::jsonb) AS updates
FROM runs r
JOIN bus_routes route ON route.feed_version_id = $1 AND route.route_id = r.route_id
LEFT JOIN bus_agencies agency ON agency.feed_version_id = $1 AND agency.agency_id = route.agency_id
JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object(
        'sequence', s.stop_sequence, 'stop_id', s.stop_id,
        'name', COALESCE(NULLIF(BTRIM(b.stop_name), ''), s.stop_id),
        'arrival', COALESCE(s.arrival_seconds, s.departure_seconds),
        'departure', COALESCE(s.departure_seconds, s.arrival_seconds)
    ) ORDER BY s.stop_sequence) AS entries, MAX(s.stop_sequence) AS alighting
    FROM bus_timetable_stop_times s
    CROSS JOIN LATERAL (
        SELECT stop_name FROM bus_stops WHERE feed_version_id = $1 AND stop_id = s.stop_id LIMIT 1
    ) b
    WHERE s.feed_version_id = $1 AND s.trip_id = r.trip_id
      AND COALESCE(s.departure_seconds, s.arrival_seconds) IS NOT NULL
) stops ON stops.entries IS NOT NULL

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

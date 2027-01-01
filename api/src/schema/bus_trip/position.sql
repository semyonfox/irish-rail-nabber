WITH vehicles AS MATERIALIZED (
    SELECT trip_id, route_id, latitude, longitude, last_seen_at, source_timestamp,
           vehicle_id, schedule_relationship, count(*) OVER (PARTITION BY trip_id) AS matches
    FROM bus_vehicle_positions
    WHERE feed_version_id = $1 AND trip_id = ANY($2::text[]) AND service_date = $3
      AND last_seen_at >= $4::timestamptz - interval '170 seconds'
)
SELECT v.trip_id, v.latitude, v.longitude, v.last_seen_at, v.source_timestamp, t.shape_id,
       CASE WHEN v.trip_id = ANY($5::text[]) THEN (
           SELECT json_agg(json_build_array(s.stop_sequence, s.stop_id,
                      s.arrival_seconds, s.departure_seconds, b.stop_lat, b.stop_lon)
                      ORDER BY s.stop_sequence)
           FROM bus_timetable_stop_times s
           CROSS JOIN LATERAL (
               SELECT stop_lat, stop_lon FROM bus_stops
               WHERE feed_version_id = $1 AND stop_id = s.stop_id LIMIT 1
           ) b
           WHERE s.feed_version_id = $1 AND s.trip_id = v.trip_id
       ) END AS stops,
       CASE WHEN t.shape_id = ANY($6::text[]) THEN (
           SELECT json_agg(json_build_array(shape_pt_lat, shape_pt_lon) ORDER BY shape_pt_sequence)
           FROM bus_timetable_shape_points
           WHERE feed_version_id = $1 AND shape_id = t.shape_id
       ) END AS points
FROM vehicles v
JOIN bus_trips t ON t.feed_version_id = $1 AND t.trip_id = v.trip_id AND t.route_id = v.route_id
WHERE v.matches = 1 AND v.schedule_relationship = 'SCHEDULED' AND v.vehicle_id IS NOT NULL
  AND v.latitude BETWEEN -90 AND 90 AND v.longitude BETWEEN -180 AND 180
  AND v.source_timestamp IS NOT NULL AND t.shape_id IS NOT NULL

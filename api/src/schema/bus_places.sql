WITH vehicles AS MATERIALIZED (
    SELECT vehicle.feed_version_id, vehicle.trip_instance_key, vehicle.trip_id,
           vehicle.latitude, vehicle.longitude, vehicle.last_seen_at
    FROM bus_vehicle_positions vehicle
    JOIN transit_feed_versions feed
      ON feed.id = vehicle.feed_version_id
     AND feed.is_active
    WHERE vehicle.last_seen_at > NOW() - INTERVAL '5 minutes'
      AND vehicle.trip_id IS NOT NULL
      AND vehicle.latitude BETWEEN -90 AND 90
      AND vehicle.longitude BETWEEN -180 AND 180
      AND UPPER(vehicle.schedule_relationship) NOT IN ('CANCELED', 'CANCELLED', 'DELETED')
    ORDER BY vehicle.last_seen_at DESC
    LIMIT 3000
), calls AS MATERIALIZED (
    SELECT vehicle.*, call.stop_sequence, call.stop_id
    FROM vehicles vehicle
    JOIN bus_timetable_stop_times call
      ON call.feed_version_id = vehicle.feed_version_id
     AND call.trip_id = vehicle.trip_id
), near AS MATERIALIZED (
    SELECT DISTINCT ON (call.trip_instance_key)
        call.feed_version_id, call.trip_instance_key, call.trip_id, call.stop_sequence,
        NULLIF(BTRIM(stop.stop_name), '') AS stop_name,
        111195 * SQRT(
            POWER(stop.stop_lat - call.latitude, 2)
            + POWER((stop.stop_lon - call.longitude) * COS(RADIANS(call.latitude)), 2)
        ) AS metres
    FROM calls call
    JOIN bus_stops stop
      ON stop.feed_version_id = call.feed_version_id
     AND stop.stop_id = call.stop_id
    WHERE stop.stop_lat IS NOT NULL
      AND stop.stop_lon IS NOT NULL
    ORDER BY call.trip_instance_key, metres
), delays AS MATERIALIZED (
    SELECT DISTINCT ON (near.trip_instance_key)
        near.trip_instance_key,
        COALESCE(update.departure_delay_seconds, update.arrival_delay_seconds) AS seconds
    FROM near
    JOIN bus_trip_update_freshness freshness
      ON freshness.feed_version_id = near.feed_version_id
     AND freshness.trip_instance_key = near.trip_instance_key
     AND freshness.last_seen_at > NOW() - INTERVAL '5 minutes'
    JOIN bus_stop_live update
      ON update.feed_version_id = near.feed_version_id
     AND update.trip_instance_key = near.trip_instance_key
    WHERE update.stop_sequence IS NOT NULL
      AND COALESCE(update.departure_delay_seconds, update.arrival_delay_seconds) >= -3600
    ORDER BY
        near.trip_instance_key,
        update.stop_sequence <= near.stop_sequence DESC,
        ABS(update.stop_sequence - near.stop_sequence)
)
SELECT
    near.trip_id,
    near.stop_name,
    ROUND(near.metres)::int AS metres,
    ROUND(delays.seconds / 60.0)::int AS delay_minutes
FROM near
LEFT JOIN delays USING (trip_instance_key)
WHERE near.stop_name IS NOT NULL

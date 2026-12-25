SELECT
    vehicle.trip_id,
    near.stop_name,
    ROUND(near.metres)::int AS metres,
    ROUND(live.delay_seconds / 60.0)::int AS delay_minutes
FROM bus_vehicle_positions vehicle
JOIN transit_feed_versions feed
  ON feed.id = vehicle.feed_version_id
 AND feed.is_active
JOIN LATERAL (
    SELECT
        call.stop_sequence,
        NULLIF(BTRIM(stop.stop_name), '') AS stop_name,
        111195 * SQRT(
            POWER(stop.stop_lat - vehicle.latitude, 2)
            + POWER((stop.stop_lon - vehicle.longitude) * COS(RADIANS(vehicle.latitude)), 2)
        ) AS metres
    FROM bus_stop_times call
    JOIN bus_stops stop
      ON stop.feed_version_id = call.feed_version_id
     AND stop.stop_id = call.stop_id
    WHERE call.feed_version_id = vehicle.feed_version_id
      AND call.trip_id = vehicle.trip_id
      AND stop.stop_lat IS NOT NULL
      AND stop.stop_lon IS NOT NULL
    ORDER BY metres
    LIMIT 1
) near ON near.stop_name IS NOT NULL
LEFT JOIN bus_trip_update_freshness freshness
  ON freshness.feed_version_id = vehicle.feed_version_id
 AND freshness.trip_instance_key = vehicle.trip_instance_key
 AND freshness.last_seen_at > NOW() - INTERVAL '5 minutes'
LEFT JOIN LATERAL (
    SELECT COALESCE(update.departure_delay_seconds, update.arrival_delay_seconds) AS delay_seconds
    FROM bus_stop_live update
    WHERE update.feed_version_id = freshness.feed_version_id
      AND update.trip_instance_key = freshness.trip_instance_key
      AND update.stop_sequence IS NOT NULL
      AND COALESCE(update.departure_delay_seconds, update.arrival_delay_seconds) >= -3600
    ORDER BY
        update.stop_sequence <= near.stop_sequence DESC,
        ABS(update.stop_sequence - near.stop_sequence)
    LIMIT 1
) live ON TRUE
WHERE vehicle.last_seen_at > NOW() - INTERVAL '5 minutes'
  AND vehicle.trip_id IS NOT NULL
  AND vehicle.latitude BETWEEN -90 AND 90
  AND vehicle.longitude BETWEEN -180 AND 180
  AND UPPER(vehicle.schedule_relationship) NOT IN ('CANCELED', 'CANCELLED', 'DELETED')
ORDER BY vehicle.last_seen_at DESC
LIMIT 3000

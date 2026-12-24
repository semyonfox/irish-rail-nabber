SELECT feed.id AS version, feed.imported_at,
       COALESCE(NULLIF(BTRIM(a.stop_name), ''), a.stop_id) AS from_name,
       COALESCE(NULLIF(BTRIM(b.stop_name), ''), b.stop_id) AS to_name,
       (SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
        WHERE endpoint = 'nta_trip_updates' AND status = 'success'
        ORDER BY fetched_at DESC LIMIT 1) AS live_updated_at
FROM transit_feed_versions feed
JOIN bus_stops a ON a.feed_version_id = feed.id AND a.stop_id = $1
JOIN bus_stops b ON b.feed_version_id = feed.id AND b.stop_id = $2
WHERE feed.source = 'nta_gtfs' AND feed.is_active

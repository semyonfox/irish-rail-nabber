SELECT DISTINCT a.agency_name
FROM transit_feed_versions v
JOIN bus_routes r ON r.feed_version_id = v.id
JOIN bus_agencies a ON a.feed_version_id = r.feed_version_id AND a.agency_id = r.agency_id
CROSS JOIN LATERAL (
    SELECT 1 FROM bus_delay_histogram h
    WHERE h.scope_kind = 'route' AND h.feed_version_id = r.feed_version_id
      AND h.scope_id = r.route_id AND h.bucket >= $1
    LIMIT 1
) reported
WHERE a.agency_name IS NOT NULL AND v.source = 'nta_gtfs'
  AND (v.is_active OR v.imported_at >= $1 OR v.id = (
      SELECT id FROM transit_feed_versions WHERE source = 'nta_gtfs' AND imported_at < $1
      ORDER BY imported_at DESC, id DESC LIMIT 1
  ))

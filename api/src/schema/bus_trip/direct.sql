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

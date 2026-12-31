poll AS (
    SELECT max(last_seen_at) AS seen FROM bus_trip_update_freshness
    WHERE last_seen_at > %(now)s - interval '4 minutes' AND last_seen_at <= %(now)s
      AND last_seen_at > COALESCE((
            SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
            WHERE endpoint='nta_trip_updates' AND status='success'
            ORDER BY fetched_at DESC OFFSET 1 LIMIT 1
      ), '-infinity'::timestamptz)
), live AS MATERIALIZED (
    SELECT DISTINCT ON (f.trip_id,f.service_date) f.*,
           f.schedule_relationship <> 'SCHEDULED' AS cancelled,
           (f.service_date + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours' AS base
    FROM poll JOIN bus_trip_update_freshness f ON f.last_seen_at=poll.seen
    JOIN transit_feed_versions v ON v.id=f.feed_version_id AND v.is_active AND v.source='nta_gtfs'
    WHERE f.schedule_relationship IN ('SCHEDULED','CANCELED','CANCELLED','DELETED')
      AND f.service_date IS NOT NULL AND (f.source_timestamp IS NULL OR
          (f.source_timestamp > %(now)s - interval '4 minutes' AND f.source_timestamp <= %(now)s))
    ORDER BY f.trip_id, f.service_date, cancelled DESC, f.trip_instance_key
), direct AS MATERIALIZED (
    SELECT DISTINCT ON (l.trip_instance_key, p.from_codes, p.to_codes)
           l.*, p.*, f.stop_sequence AS boarding, t.stop_sequence AS alighting,
           l.base + make_interval(secs => COALESCE(f.departure_seconds,f.arrival_seconds)) AS departure
    FROM live l JOIN bus_timetable_stop_times f USING (feed_version_id,trip_id)
    JOIN pairs p ON p.from_codes[1]=f.stop_id
    JOIN bus_timetable_stop_times t ON t.feed_version_id=l.feed_version_id AND t.trip_id=l.trip_id
        AND t.stop_id=p.to_codes[1] AND t.stop_sequence>f.stop_sequence
        AND COALESCE(t.arrival_seconds,t.departure_seconds)>=COALESCE(f.departure_seconds,f.arrival_seconds)
    WHERE f.feed_version_id=(SELECT id FROM transit_feed_versions WHERE is_active AND source='nta_gtfs')
    ORDER BY l.trip_instance_key, p.from_codes, p.to_codes, f.stop_sequence, t.stop_sequence
), passed AS (
    SELECT feed_version_id,trip_instance_key,max(current_stop_sequence) AS seq
    FROM bus_vehicle_positions
    WHERE last_seen_at > %(now)s - interval '4 minutes' AND last_seen_at <= %(now)s
    GROUP BY feed_version_id,trip_instance_key
), observations AS MATERIALIZED (
    SELECT d.from_codes, d.to_codes, d.service_date, d.trip_id AS train_code, d.departure,
           d.last_seen_at AS reported_at, NULL::time AS scheduled_departure, NULL::time AS expected_departure,
           CASE WHEN d.cancelled THEN d.last_seen_at END AS cancelled_at,
           COALESCE(NULLIF(r.route_short_name,''), r.route_id) AS label,
           CASE WHEN d.cancelled THEN 'nta_cancelled' WHEN u.seq=d.boarding THEN 'reported'
                ELSE 'carried_forward' END AS source,
           CASE WHEN NOT d.cancelled THEN u.seconds END AS seconds,
           coalesce(v.seq > d.boarding,false) AS departed
    FROM direct d JOIN bus_trips tr USING (feed_version_id,trip_id)
    JOIN bus_routes r USING (feed_version_id,route_id)
    LEFT JOIN passed v USING (feed_version_id,trip_instance_key)
    LEFT JOIN LATERAL (
        SELECT s.stop_sequence AS seq, b.schedule_relationship AS relationship,
               COALESCE(
                  CASE WHEN b.departure_time IS NOT NULL
                       THEN extract(epoch FROM b.departure_time-d.base)::bigint
                            - COALESCE(s.departure_seconds,s.arrival_seconds)
                       ELSE b.departure_delay_seconds END,
                  CASE WHEN b.arrival_time IS NOT NULL
                       THEN extract(epoch FROM b.arrival_time-d.base)::bigint
                            - COALESCE(s.arrival_seconds,s.departure_seconds)
                       ELSE b.arrival_delay_seconds END
               ) AS seconds
        FROM bus_stop_live b
        JOIN LATERAL (
            SELECT stop_sequence, departure_seconds, arrival_seconds, count(*) OVER () AS matches
            FROM bus_timetable_stop_times WHERE feed_version_id=d.feed_version_id AND trip_id=d.trip_id
              AND stop_id=b.stop_id AND (b.stop_sequence IS NULL OR stop_sequence=b.stop_sequence)
        ) s ON s.matches=1 AND s.stop_sequence<=d.boarding
        WHERE b.feed_version_id=d.feed_version_id AND b.trip_instance_key=d.trip_instance_key
          AND (s.stop_sequence=d.boarding OR b.schedule_relationship IS DISTINCT FROM 'SKIPPED')
        ORDER BY s.stop_sequence DESC,b.fetched_at DESC LIMIT 1
    ) u ON NOT d.cancelled
    WHERE d.cancelled OR (COALESCE(u.relationship,'SCHEDULED')='SCHEDULED'
        AND u.seconds BETWEEN -3600 AND 43200 AND NOT EXISTS (
            SELECT FROM bus_stop_live b WHERE b.feed_version_id=d.feed_version_id
            AND b.trip_instance_key=d.trip_instance_key AND b.schedule_relationship='SKIPPED'
            AND (b.stop_sequence=d.alighting OR (b.stop_sequence IS NULL AND b.stop_id=d.to_codes[1]))
        ))
)

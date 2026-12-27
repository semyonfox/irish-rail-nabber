recent AS MATERIALIZED (
    SELECT train_code, train_date, location_code AS code FROM train_movements
    WHERE fetched_at >= %(since)s AND fetched_at < %(until)s AND location_type IS DISTINCT FROM 'T'
    UNION
    SELECT train_code, train_date, station_code FROM station_events
    WHERE fetched_at >= %(since)s AND fetched_at < %(until)s AND location_type IS DISTINCT FROM 'T'
), direct AS MATERIALIZED (
    SELECT p.*, f.service_date, f.train_code, f.departure, c.last_seen AS cancelled_at,
           dest.station_desc AS label
    FROM pairs p
    JOIN rail_timetable_calls f ON f.station_code = ANY(p.from_codes)
        AND f.departure >= %(now)s - INTERVAL '12 hours'
        AND f.departure < %(now)s + INTERVAL '24 hours'
    JOIN stations dest ON dest.station_code = p.to_codes[1]
    LEFT JOIN rail_trip_cancellations c USING (service_date, trip_id)
    WHERE (c.last_seen IS NOT NULL
        OR (f.train_code,f.service_date,p.from_codes[1]) IN (SELECT * FROM recent)
        OR (cardinality(p.from_codes)>1 AND (f.train_code,f.service_date,p.from_codes[2]) IN (SELECT * FROM recent))
    ) AND EXISTS (
        SELECT 1 FROM rail_timetable_calls t
        WHERE t.service_date = f.service_date AND t.trip_id = f.trip_id
          AND t.stop_order > f.stop_order AND t.station_code = ANY(p.to_codes)
    )
), observations AS MATERIALIZED (
SELECT d.*, live.*, NULL::bigint AS seconds
FROM direct d
CROSS JOIN LATERAL (
    WITH movements AS MATERIALIZED (
        SELECT location_code, location_order, actual_departure, actual_arrival,
               expected_departure, scheduled_departure, fetched_at, id
        FROM train_movements
        WHERE train_code = d.train_code AND train_date = d.service_date
          AND fetched_at >= %(cutoff)s AND fetched_at < %(until)s
          AND location_type IS DISTINCT FROM 'T'
    ), reports AS (
        (SELECT expected_departure, scheduled_departure, fetched_at, 'board' AS source,
                lower(status) = 'departed' AS departed
         FROM station_events
         WHERE train_code = d.train_code AND train_date = d.service_date
           AND station_code = ANY(d.from_codes)
           AND fetched_at >= %(cutoff)s AND fetched_at < %(until)s
           AND location_type IS DISTINCT FROM 'T'
         ORDER BY fetched_at DESC, id DESC LIMIT 1)
        UNION ALL
        (SELECT expected_departure, scheduled_departure, fetched_at, 'movement',
                actual_departure IS NOT NULL
         FROM movements WHERE location_code = ANY(d.from_codes)
         ORDER BY fetched_at DESC, id DESC LIMIT 1)
    )
    SELECT r.expected_departure, r.scheduled_departure, r.source,
           r.fetched_at AT TIME ZONE 'UTC' AS reported_at,
           EXISTS (SELECT 1 FROM reports WHERE departed)
           OR (SELECT train_status FROM train_snapshots
               WHERE train_code = d.train_code AND train_date = d.service_date
                 AND fetched_at >= %(cutoff)s AND fetched_at < %(until)s
               ORDER BY fetched_at DESC, id DESC LIMIT 1) IS NOT DISTINCT FROM 'T'
           OR EXISTS (
               SELECT 1 FROM movements m
               WHERE (m.location_code = ANY(d.from_codes) AND m.actual_departure IS NOT NULL)
                  OR ((m.actual_arrival IS NOT NULL OR m.actual_departure IS NOT NULL)
                      AND (m.location_code = ANY(d.to_codes)
                           OR m.location_order > (SELECT min(location_order) FROM movements
                                                  WHERE location_code = ANY(d.from_codes))))
           ) AS departed
    FROM (SELECT 1) seed
    LEFT JOIN LATERAL (SELECT * FROM reports ORDER BY fetched_at DESC LIMIT 1) r ON true
) live
WHERE (d.cancelled_at IS NOT NULL OR live.expected_departure IS NOT NULL)
    AND (NOT live.departed OR d.departure > %(now)s)
)

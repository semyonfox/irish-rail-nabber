WITH direct AS MATERIALIZED (
    SELECT a.id AS alert_id, a.subscriber_id, a.from_codes, a.to_codes, a.days,
           a.starts_at, a.ends_at, a.min_delay_minutes, f.service_date,
           f.train_code, f.departure, c.last_seen AS cancelled_at
    FROM rail_trip_alerts a
    JOIN rail_timetable_calls f ON f.station_code = ANY(a.from_codes)
        AND f.departure >= %(now)s - INTERVAL '12 hours'
        AND f.departure < %(now)s + INTERVAL '24 hours'
    LEFT JOIN rail_trip_cancellations c USING (service_date, trip_id)
    WHERE EXISTS (
        SELECT 1 FROM rail_timetable_calls t
        WHERE t.service_date = f.service_date AND t.trip_id = f.trip_id
          AND t.stop_order > f.stop_order AND t.station_code = ANY(a.to_codes)
    )
), feeds AS (
    SELECT
        (SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
         WHERE endpoint = 'getStationDataByCodeXML' AND status = 'success'
         ORDER BY fetched_at DESC LIMIT 1) AS board_poll,
        (SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
         WHERE endpoint = 'getTrainMovementsXML' AND status = 'success'
         ORDER BY fetched_at DESC LIMIT 1) AS movement_poll
)
SELECT d.*, feeds.*, live.*, prior.alert_number, prior.delay_minutes AS prior_delay,
       prior.cancelled AS prior_cancelled,
       last.last_decision, last.last_delay
FROM direct d
CROSS JOIN feeds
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
LEFT JOIN LATERAL (
    SELECT alert_number, delay_minutes, cancelled
    FROM rail_trip_alert_log
    WHERE subscriber_id = d.subscriber_id AND service_date = d.service_date
      AND train_code = d.train_code AND alert_number IS NOT NULL
    ORDER BY alert_number DESC LIMIT 1
) prior ON true
LEFT JOIN LATERAL (
    SELECT decision AS last_decision, delay_minutes AS last_delay
    FROM rail_trip_alert_log
    WHERE subscriber_id = d.subscriber_id AND service_date = d.service_date
      AND train_code = d.train_code AND alert_id = d.alert_id
    ORDER BY id DESC LIMIT 1
) last ON true
WHERE d.cancelled_at IS NOT NULL OR live.expected_departure IS NOT NULL
ORDER BY d.departure, d.min_delay_minutes, d.alert_id

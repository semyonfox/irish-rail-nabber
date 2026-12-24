WITH direct AS (
    SELECT f.service_date, f.trip_id, f.train_code, f.departure, t.arrival, f.headsign
    FROM rail_timetable_calls f
    JOIN rail_timetable_calls t USING (service_date, trip_id)
    WHERE f.station_code = ANY($1) AND t.station_code = ANY($2)
      AND f.stop_order < t.stop_order AND f.departure >= $3::timestamptz - INTERVAL '12 hours'
), candidates AS (
    SELECT * FROM direct WHERE departure < $3
    UNION ALL
    (SELECT * FROM direct WHERE departure >= $3 ORDER BY departure, train_code LIMIT $4)
)
SELECT c.trip_id, c.service_date, c.train_code, c.departure, c.arrival,
       origin.station_desc AS origin, c.headsign AS destination,
       cancelled.trip_id IS NOT NULL AS cancelled
FROM candidates c
LEFT JOIN rail_trip_cancellations cancelled USING (service_date, trip_id)
LEFT JOIN LATERAL (
    SELECT s.station_desc
    FROM rail_timetable_calls first_call JOIN stations s USING (station_code)
    WHERE first_call.service_date = c.service_date AND first_call.trip_id = c.trip_id
    ORDER BY stop_order LIMIT 1
) origin ON true

WITH calls AS MATERIALIZED (
    SELECT DISTINCT ON (a.trip_id, a.stop_sequence)
           a.trip_id, a.stop_sequence AS boarding, b.stop_sequence AS alighting,
           COALESCE(a.departure_seconds, a.arrival_seconds) AS departure,
           COALESCE(b.arrival_seconds, b.departure_seconds) AS arrival
    FROM bus_timetable_stop_times a
    JOIN bus_timetable_stop_times b ON b.feed_version_id = $1 AND b.stop_id = $3
        AND b.trip_id = a.trip_id AND b.stop_sequence > a.stop_sequence
    WHERE a.feed_version_id = $1 AND a.stop_id = $2
      AND COALESCE(b.arrival_seconds, b.departure_seconds) >= COALESCE(a.departure_seconds, a.arrival_seconds)
    ORDER BY a.trip_id, a.stop_sequence, b.stop_sequence
),

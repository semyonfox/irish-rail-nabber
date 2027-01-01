WITH days AS MATERIALIZED (
    SELECT day::date AS service_date,
           (day::date + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours' AS base
    FROM generate_series($5::date - 1, $5::date + 1, interval '1 day') day
), a AS MATERIALIZED (
    SELECT s.trip_id, s.stop_sequence, d.service_date, d.base,
           d.base + make_interval(secs => COALESCE(s.departure_seconds, s.arrival_seconds)) AS departure
    FROM bus_timetable_stop_times s
    JOIN bus_trips t ON t.feed_version_id = $1 AND t.trip_id = s.trip_id
    JOIN bus_service_dates calendar ON calendar.feed_version_id = $1 AND calendar.service_id = t.service_id
    JOIN days d USING (service_date)
    WHERE s.feed_version_id = $1 AND s.stop_id = $2
      AND d.base + make_interval(secs => COALESCE(s.departure_seconds, s.arrival_seconds))
          BETWEEN $4::timestamptz AND $4::timestamptz + interval '90 minutes'
), b AS MATERIALIZED (
    SELECT s.trip_id, s.stop_sequence, d.service_date, d.base,
           d.base + make_interval(secs => COALESCE(s.arrival_seconds, s.departure_seconds)) AS arrival
    FROM bus_timetable_stop_times s
    JOIN bus_trips t ON t.feed_version_id = $1 AND t.trip_id = s.trip_id
    JOIN bus_service_dates calendar ON calendar.feed_version_id = $1 AND calendar.service_id = t.service_id
    JOIN days d USING (service_date)
    WHERE s.feed_version_id = $1 AND s.stop_id = $3
      AND d.base + make_interval(secs => COALESCE(s.arrival_seconds, s.departure_seconds))
          BETWEEN $4::timestamptz AND $4::timestamptz + interval '12 hours'
), o AS MATERIALIZED (
    SELECT a.*, s.stop_id, s.stop_sequence AS alighting,
           a.base + make_interval(secs => COALESCE(s.arrival_seconds, s.departure_seconds)) AS arrival
    FROM a JOIN bus_timetable_stop_times s ON s.feed_version_id = $1 AND s.trip_id = a.trip_id
         AND s.stop_sequence > a.stop_sequence
    WHERE s.stop_id <> $3
), i AS MATERIALIZED (
    SELECT b.*, s.stop_id, s.stop_sequence AS boarding,
           b.base + make_interval(secs => COALESCE(s.departure_seconds, s.arrival_seconds)) AS departure
    FROM b JOIN bus_timetable_stop_times s ON s.feed_version_id = $1 AND s.trip_id = b.trip_id
         AND s.stop_sequence < b.stop_sequence
    WHERE s.stop_id <> $2
), near AS MATERIALIZED (
    SELECT x.stop_id AS off_id, y.stop_id AS on_id,
           COALESCE(NULLIF(BTRIM(x.stop_name), ''), x.stop_id) AS off_name,
           COALESCE(NULLIF(BTRIM(y.stop_name), ''), y.stop_id) AS on_name,
           CASE WHEN x.stop_id = y.stop_id THEN 0 ELSE
             6371000 * 2 * asin(least(1.0, sqrt(
               power(sin(radians(x.stop_lat - y.stop_lat) / 2), 2)
               + cos(radians(x.stop_lat)) * cos(radians(y.stop_lat))
               * power(sin(radians(x.stop_lon - y.stop_lon) / 2), 2)))) END AS metres
    FROM (SELECT DISTINCT stop_id FROM o) p
    JOIN bus_stops x ON x.feed_version_id = $1 AND x.stop_id = p.stop_id
    JOIN (SELECT DISTINCT stop_id FROM i) q ON true
    JOIN bus_stops y ON y.feed_version_id = $1 AND y.stop_id = q.stop_id
    WHERE x.stop_id = y.stop_id OR (
        abs(x.stop_lat - y.stop_lat) < 0.00225 AND abs(x.stop_lon - y.stop_lon) < 0.0041
    )
), i_at AS MATERIALIZED (
    -- the planner can expect one row in each list here and compare every bus with every other,
    -- so group by stop, and pair them below in a subquery that can't move ahead of the stops
    SELECT stop_id, array_agg(i) AS buses FROM i GROUP BY stop_id
), paths AS (
    SELECT DISTINCT ON (o.trip_id, o.service_date, i.trip_id, i.service_date)
        o.trip_id AS first_trip, o.service_date AS first_day,
        o.stop_sequence AS first_boarding, o.alighting AS first_alighting,
        o.departure AS first_departure, o.arrival AS first_arrival,
        i.trip_id AS second_trip, i.service_date AS second_day,
        i.boarding AS second_boarding, i.stop_sequence AS second_alighting,
        i.departure AS second_departure, i.arrival AS second_arrival,
        n.off_id, n.on_id, n.off_name, n.on_name,
        ceil(n.metres)::int AS walking_metres, ceil(n.metres)::int + 120 AS change_seconds
    FROM o JOIN near n ON n.off_id = o.stop_id AND n.metres <= 250
    JOIN i_at ON i_at.stop_id = n.on_id
    CROSS JOIN LATERAL (
        SELECT * FROM unnest(i_at.buses) AS bus(
            trip_id text, stop_sequence int, service_date date, base timestamptz, arrival timestamptz,
            stop_id text, boarding int, departure timestamptz
        )
        WHERE n.off_id = o.stop_id AND bus.stop_id = n.on_id
          AND (bus.trip_id, bus.service_date) <> (o.trip_id, o.service_date)
          AND bus.departure BETWEEN o.arrival + make_interval(secs => ceil(n.metres)::int + 120)
                                AND o.arrival + interval '60 minutes'
        OFFSET 0
    ) i
    WHERE o.arrival >= o.departure AND i.arrival >= i.departure
    -- the vehicles are fixed, so take the safest place to change. past ten spare
    -- minutes a shorter walk matters more
    ORDER BY o.trip_id, o.service_date, i.trip_id, i.service_date,
             least(EXTRACT(EPOCH FROM i.departure - o.arrival) - ceil(n.metres) - 120, 600) DESC,
             n.metres, o.alighting, i.boarding
), ranked AS (
    -- a busy stop pairs one bus with dozens, and those would fill the whole list
    SELECT *, row_number() OVER (
        PARTITION BY first_trip, first_day ORDER BY second_arrival, second_departure DESC, second_trip
    ) AS place
    FROM paths
)
SELECT * FROM ranked WHERE place <= 4
ORDER BY first_departure, second_arrival, first_trip, second_trip LIMIT 60

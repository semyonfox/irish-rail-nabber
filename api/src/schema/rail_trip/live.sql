WITH boards AS MATERIALIZED (
    SELECT id, train_date, train_code, station_code, location_type, origin, destination,
           scheduled_departure, expected_departure, scheduled_arrival, expected_arrival,
           last_location, origin_time, fetched_at
    FROM station_events
    WHERE station_code = ANY($1) AND fetched_at >= $3 AND fetched_at < $4
      AND train_date BETWEEN $5::date - 1 AND $5::date + 1
), reports AS (
    (SELECT DISTINCT ON (train_date, train_code, station_code)
            train_date, train_code, station_code, location_type, origin, destination,
            scheduled_departure, expected_departure, NULL::time AS actual_departure,
            scheduled_arrival, expected_arrival, NULL::time AS actual_arrival,
            last_location, fetched_at, NULL::int AS stop_order, origin_time
     FROM boards
     ORDER BY train_date, train_code, station_code, fetched_at DESC, id DESC)
    UNION ALL
    (SELECT DISTINCT ON (train_date, train_code, location_code)
            train_date, train_code, location_code, location_type, train_origin, train_destination,
            scheduled_departure, expected_departure, actual_departure,
            scheduled_arrival, expected_arrival, actual_arrival,
            NULL::text, fetched_at, location_order, NULL::time
     FROM train_movements
     WHERE location_code = ANY($1) AND fetched_at >= $3 AND fetched_at < $4
       AND train_date BETWEEN $5::date - 1 AND $5::date + 1
     ORDER BY train_date, train_code, location_code, fetched_at DESC, id DESC)
), calls AS (
    SELECT train_date AS service_date, train_code, station_code = ANY($2) AS departing,
           stop_order, NULLIF(origin, '') AS origin, NULLIF(destination, '') AS destination,
           -- boards can start with where the train's last run ended
           CASE WHEN last_location <> '' AND (
               SELECT TRUE FROM train_movements m
               WHERE m.train_code = reports.train_code AND m.train_date = reports.train_date
                 AND m.fetched_at >= $3 AND m.fetched_at < $4
                 AND (m.actual_arrival IS NOT NULL OR m.actual_departure IS NOT NULL)
               LIMIT 1
           ) THEN last_location END AS last_location, fetched_at, origin_time,
           CASE WHEN station_code = ANY($2) THEN scheduled_departure ELSE scheduled_arrival END AS scheduled,
           CASE WHEN station_code = ANY($2) THEN expected_departure ELSE expected_arrival END AS expected,
           CASE WHEN station_code = ANY($2) THEN actual_departure ELSE actual_arrival END AS actual
    FROM reports
    WHERE location_type IS DISTINCT FROM 'T'
      AND location_type IS DISTINCT FROM (CASE WHEN station_code = ANY($2) THEN 'D' ELSE 'O' END)
), dated AS MATERIALIZED (
    -- a stop in the small hours, timed before its train's origin, is on the next day.
    -- later in the day that only means the train was cut short
    SELECT c.*, service_date + scheduled + CASE WHEN scheduled < TIME '06:00' AND scheduled < COALESCE(origin_time, (
               SELECT o.scheduled_departure FROM train_movements o
               WHERE o.train_code = c.train_code AND o.train_date = c.service_date
                 AND o.fetched_at >= $3 AND o.fetched_at < $4 AND o.location_type = 'O'
               ORDER BY o.fetched_at DESC LIMIT 1
           )) THEN INTERVAL '1 day' ELSE INTERVAL '0' END AS due
    FROM calls c
)
SELECT service_date, train_code, departing, stop_order, origin, destination, last_location, fetched_at,
       due AT TIME ZONE 'Europe/Dublin' AS scheduled,
       (due + ((extract(epoch FROM expected - scheduled)::int + 129600) % 86400 - 43200) * INTERVAL '1 second')
           AT TIME ZONE 'Europe/Dublin' AS expected,
       (due + ((extract(epoch FROM actual - scheduled)::int + 129600) % 86400 - 43200) * INTERVAL '1 second')
           AT TIME ZONE 'Europe/Dublin' AS actual
FROM dated

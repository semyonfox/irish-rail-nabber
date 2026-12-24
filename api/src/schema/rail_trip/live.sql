WITH boards AS MATERIALIZED (
    SELECT id, train_date, train_code, station_code, location_type, origin, destination,
           scheduled_departure, expected_departure, scheduled_arrival, expected_arrival,
           last_location, fetched_at
    FROM station_events
    WHERE station_code = ANY($1) AND fetched_at >= $3 AND fetched_at < $4
      AND train_date BETWEEN $5::date - 1 AND $5::date + 1
), reports AS (
    (SELECT DISTINCT ON (train_date, train_code, station_code)
            train_date, train_code, station_code, location_type, origin, destination,
            scheduled_departure, expected_departure, NULL::time AS actual_departure,
            scheduled_arrival, expected_arrival, NULL::time AS actual_arrival,
            last_location, fetched_at, NULL::int AS stop_order
     FROM boards
     ORDER BY train_date, train_code, station_code, fetched_at DESC, id DESC)
    UNION ALL
    (SELECT DISTINCT ON (train_date, train_code, location_code)
            train_date, train_code, location_code, location_type, train_origin, train_destination,
            scheduled_departure, expected_departure, actual_departure,
            scheduled_arrival, expected_arrival, actual_arrival,
            NULL::text, fetched_at, location_order
     FROM train_movements
     WHERE location_code = ANY($1) AND fetched_at >= $3 AND fetched_at < $4
       AND train_date BETWEEN $5::date - 1 AND $5::date + 1
     ORDER BY train_date, train_code, location_code, fetched_at DESC, id DESC)
), calls AS (
    SELECT train_date AS service_date, train_code, station_code = ANY($2) AS departing,
           stop_order, NULLIF(origin, '') AS origin, NULLIF(destination, '') AS destination,
           NULLIF(last_location, '') AS last_location, fetched_at,
           (fetched_at AT TIME ZONE 'UTC' AT TIME ZONE 'Europe/Dublin') AS local_fetch,
           CASE WHEN station_code = ANY($2) THEN scheduled_departure ELSE scheduled_arrival END AS scheduled,
           CASE WHEN station_code = ANY($2) THEN expected_departure ELSE expected_arrival END AS expected,
           CASE WHEN station_code = ANY($2) THEN actual_departure ELSE actual_arrival END AS actual
    FROM reports
    WHERE location_type IS DISTINCT FROM 'T'
      AND location_type IS DISTINCT FROM (CASE WHEN station_code = ANY($2) THEN 'D' ELSE 'O' END)
)
SELECT service_date, train_code, departing, stop_order, origin, destination, last_location, fetched_at,
       (((local_fetch + INTERVAL '12 hours' - (scheduled - TIME '00:00'))::date + scheduled)
           AT TIME ZONE 'Europe/Dublin') AS scheduled,
       (((local_fetch + INTERVAL '12 hours' - (expected - TIME '00:00'))::date + expected)
           AT TIME ZONE 'Europe/Dublin') AS expected,
       (((local_fetch + INTERVAL '12 hours' - (actual - TIME '00:00'))::date + actual)
           AT TIME ZONE 'Europe/Dublin') AS actual
FROM calls

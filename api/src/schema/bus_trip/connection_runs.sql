WITH legs AS MATERIALIZED (
    SELECT * FROM jsonb_to_recordset($2::jsonb) AS leg(
        trip_id text, service_date date, boarding int, alighting int,
        departure timestamptz, arrival timestamptz
    )
), calls AS MATERIALIZED (SELECT DISTINCT trip_id FROM legs),

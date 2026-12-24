COPY (
    SELECT train_code, location_order, location_code, fetched_at, auto_departure
    FROM train_movements
    WHERE train_date = :'day'::date
      AND fetched_at >= (:'day'::date - 1)::timestamp
      AND fetched_at < (:'day'::date + 1 + time '04:00') AT TIME ZONE 'Europe/Dublin' AT TIME ZONE 'UTC'
      AND location_type IN ('O', 'S', 'T')
      AND actual_departure IS NOT NULL
) TO STDOUT WITH (FORMAT csv);

SELECT trip.ordinal
FROM unnest($1::text[], $2::date[]) WITH ORDINALITY AS trip(train_code, service_date, ordinal)
CROSS JOIN LATERAL (
    SELECT 1
    FROM train_movements m
    WHERE m.train_code = trip.train_code AND m.train_date = trip.service_date
      AND m.fetched_at >= $3 AND m.fetched_at < $4
      AND (m.actual_arrival IS NOT NULL OR m.actual_departure IS NOT NULL)
    LIMIT 1
) passing

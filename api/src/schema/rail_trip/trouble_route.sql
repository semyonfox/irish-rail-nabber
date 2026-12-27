SELECT r.ordinal, path.stops
FROM unnest($1::text[], $2::date[], $3::text[]) WITH ORDINALITY AS r(code, day, trip_id, ordinal)
CROSS JOIN LATERAL (
    WITH latest AS MATERIALIZED (
        SELECT DISTINCT ON (location_order) location_order, location_code, location_type,
               actual_arrival, actual_departure, scheduled_departure
        FROM train_movements
        WHERE train_code = r.code AND train_date = r.day AND fetched_at >= $4 AND fetched_at <= $5
          AND location_code <> '' AND location_type IN ('O','S','D','T')
        ORDER BY location_order, fetched_at DESC, id DESC
    ), position AS (
        SELECT max(location_order) FILTER (WHERE
                 (location_type <> 'D' AND actual_departure IS NOT NULL) OR
                 (location_type = 'T' AND actual_arrival IS NOT NULL)) AS passing,
               max(location_order) FILTER (WHERE
                 (location_type <> 'O' AND actual_arrival IS NOT NULL) OR
                 (location_type <> 'D' AND actual_departure IS NOT NULL)) AS furthest
        FROM latest
    ), route AS (
        SELECT location_order AS n, location_code AS code
        FROM latest, position
        WHERE (location_order = passing OR (location_order > passing AND location_type IN ('S','D')))
          AND (SELECT min(location_order) FROM latest
               WHERE location_code = ANY($6) AND location_type IN ('S','D')) > furthest
        UNION ALL
        SELECT location_order, location_code
        FROM latest, position
        WHERE furthest IS NULL AND r.trip_id IS NULL AND location_type <> 'T'
          AND EXISTS (
              SELECT 1 FROM latest o WHERE o.location_type = 'O'
                AND (extract(epoch FROM o.scheduled_departure -
                     ($5::timestamp AT TIME ZONE 'UTC' AT TIME ZONE 'Europe/Dublin')::time)::int
                     + 86400) % 86400 <= 3600
          )
        UNION ALL
        SELECT stop_order, station_code
        FROM rail_timetable_calls, position
        WHERE service_date = r.day AND trip_id = r.trip_id AND furthest IS NULL
          AND (SELECT departure FROM rail_timetable_calls
               WHERE service_date = r.day AND trip_id = r.trip_id ORDER BY stop_order LIMIT 1)
              BETWEEN ($5::timestamp AT TIME ZONE 'UTC') AND ($5::timestamp AT TIME ZONE 'UTC') + interval '1 hour'
    )
    SELECT array_agg(code ORDER BY n) AS stops
    FROM route WHERE n <= (SELECT min(n) FROM route WHERE code = ANY($6))
    HAVING count(*) >= 2
) path

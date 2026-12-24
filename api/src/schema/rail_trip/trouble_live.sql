WITH trains AS MATERIALIZED (
    SELECT DISTINCT train_date, train_code
    FROM train_movements
    WHERE fetched_at > $2 AND fetched_at <= $1 AND auto_arrival AND actual_arrival IS NOT NULL
      AND train_date BETWEEN (($1::timestamp AT TIME ZONE 'UTC' AT TIME ZONE 'Europe/Dublin')
                              - interval '4 hours')::date
                         AND ($1::timestamp AT TIME ZONE 'UTC' AT TIME ZONE 'Europe/Dublin')::date
)
SELECT t.train_date, t.train_code, p.from_code, p.to_code, p.fetched_at, p.change_s,
       (t.train_date + 1 + time '04:00') AT TIME ZONE 'Europe/Dublin' AS closes_at
FROM trains t
CROSS JOIN LATERAL (
    WITH calls AS MATERIALIZED (
        SELECT id, fetched_at, location_order, location_code, location_type, auto_arrival,
               actual_arrival, scheduled_arrival, actual_departure, scheduled_departure
        FROM train_movements
        WHERE train_date = t.train_date AND train_code = t.train_code
          AND fetched_at >= $3 AND fetched_at <= $1 AND location_type IN ('O','S','D')
    ), first_seen AS MATERIALIZED (
        SELECT location_order, min(fetched_at) AS seen
        FROM calls GROUP BY location_order
    ), arrivals AS (
        SELECT DISTINCT ON (location_order) *,
               (extract(epoch FROM (fetched_at AT TIME ZONE 'UTC' AT TIME ZONE 'Europe/Dublin')::time
                 - actual_arrival) + 129600) % 86400 - 43200 AS arrival_age
        FROM calls
        WHERE location_type <> 'O' AND auto_arrival
          AND actual_arrival IS NOT NULL AND scheduled_arrival IS NOT NULL
        ORDER BY location_order, fetched_at, id
    ), departing AS MATERIALIZED (
        SELECT *,
               (extract(epoch FROM (fetched_at AT TIME ZONE 'UTC' AT TIME ZONE 'Europe/Dublin')::time
                 - actual_departure) + 129600) % 86400 - 43200 AS departure_age
        FROM calls
        WHERE location_type <> 'D' AND auto_arrival
          AND actual_departure IS NOT NULL AND scheduled_departure IS NOT NULL
    ), departures AS (
        SELECT DISTINCT ON (location_order) *
        FROM departing WHERE departure_age BETWEEN -30 AND 300
        ORDER BY location_order, fetched_at, id
    )
    SELECT d.location_code AS from_code, a.location_code AS to_code, a.fetched_at,
           (extract(epoch FROM a.actual_arrival - a.scheduled_arrival)::int + 129600) % 86400
         - (extract(epoch FROM d.actual_departure - d.scheduled_departure)::int + 129600) % 86400 AS change_s
    FROM arrivals a
    JOIN departures d ON d.location_order = (
        SELECT max(c.location_order) FROM first_seen c
        WHERE c.location_order < a.location_order AND c.seen <= a.fetched_at
    )
    WHERE a.fetched_at > $2 AND d.fetched_at <= a.fetched_at
      AND a.arrival_age BETWEEN -30 AND 300
      AND a.fetched_at - a.arrival_age * interval '1 second'
          > d.fetched_at - d.departure_age * interval '1 second'
      AND a.location_code <> d.location_code
) p
WHERE abs(p.change_s) <= 3600
ORDER BY p.fetched_at DESC

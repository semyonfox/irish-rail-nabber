WITH passing AS (
    SELECT r.ordinal, r.train_code, m.padding_s, m.late_padding_s,
           p.source, p.target,
           (extract(epoch FROM p.actual - p.scheduled)::int + 129600) % 86400 - 43200 AS delay_s,
           (extract(epoch FROM p.arrival - (p.fetched_at AT TIME ZONE 'UTC'
             AT TIME ZONE 'Europe/Dublin')::time)::int + 129600) % 86400 - 43200 AS remaining
    FROM unnest($1::text[], $2::date[]) WITH ORDINALITY AS r(train_code, service_date, ordinal)
    JOIN rail_range_model m ON r.service_date > m.through_date
    CROSS JOIN LATERAL (
        WITH latest AS MATERIALIZED (
            SELECT DISTINCT ON (location_order) location_order, location_code, location_type,
                   scheduled_departure, scheduled_arrival, expected_arrival, actual_arrival,
                   actual_departure, fetched_at
            FROM train_movements
            WHERE train_code = r.train_code AND train_date = r.service_date
              AND fetched_at >= $3 AND fetched_at < $4 AND location_code <> ''
            ORDER BY location_order, fetched_at DESC, id DESC
        )
        SELECT x.location_code AS source, y.location_code AS target, x.fetched_at,
               y.scheduled_arrival AS arrival,
               CASE WHEN x.location_type = 'T' AND x.actual_departure IS NULL
                    THEN x.actual_arrival ELSE x.actual_departure END AS actual,
               CASE WHEN x.location_type = 'T' AND x.actual_departure IS NULL
                    THEN x.scheduled_arrival ELSE x.scheduled_departure END AS scheduled,
               left(r.train_code, 1) || ' ' || o.location_code || '>' || d.location_code AS service
        FROM latest x, latest y, latest o, latest d
        WHERE o.location_type = 'O' AND d.location_type = 'D'
          AND y.location_code = ANY($5) AND y.location_type IN ('S','D')
          AND y.expected_arrival IS NOT NULL AND y.scheduled_arrival IS NOT NULL
          AND x.location_type IN ('O','S','T')
          AND (x.actual_departure IS NOT NULL OR (x.location_type = 'T' AND x.actual_arrival IS NOT NULL))
          AND x.location_order < y.location_order
          AND NOT EXISTS (
              SELECT 1 FROM latest z WHERE z.location_order >= y.location_order
                AND (z.actual_arrival IS NOT NULL OR (z.location_type <> 'D' AND z.actual_departure IS NOT NULL))
          )
        ORDER BY x.location_order DESC, y.location_order
        LIMIT 1
    ) p
    WHERE p.target = ANY(m.targets) AND p.service = ANY(m.services) AND p.scheduled IS NOT NULL
)
SELECT p.ordinal, p.delay_s,
       CASE WHEN p.delay_s >= 300 THEN p.late_padding_s ELSE p.padding_s END AS padding_s,
       sample.changes_s, sample.cumulative, sample.runs
FROM passing p
CROSS JOIN LATERAL (
    SELECT h.changes_s, h.cumulative, h.runs
    FROM (VALUES
        (p.train_code, p.source, p.target, -1),
        ('', '', '', 4 * width_bucket(p.remaining, ARRAY[600,1800,3600])
                       + width_bucket(p.delay_s, ARRAY[0,120,300])),
        ('', '', '', 16)
    ) choice(train_code, from_code, to_code, bucket)
    JOIN rail_arrival_ranges h USING (train_code, from_code, to_code, bucket)
    ORDER BY choice.bucket
    LIMIT 1
) sample

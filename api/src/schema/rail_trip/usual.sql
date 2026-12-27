SELECT trip.ordinal, array_agg(delay) AS delays, count(*)::int AS runs, min(h.service_date) AS since,
       count(*) FILTER (WHERE delay <= 300)::int AS within_5,
       count(*) FILTER (WHERE delay > 300 AND delay <= 600)::int AS late_6_to_10,
       count(*) FILTER (WHERE delay > 600)::int AS over_10,
       round((percentile_cont(0.5) WITHIN GROUP (ORDER BY delay) / 60)::numeric)::int AS median
FROM unnest($1::text[], $2::date[], $3::timestamptz[]) WITH ORDINALITY
     AS trip(train_code, service_date, arrival, ordinal)
CROSS JOIN LATERAL (
    SELECT DISTINCT ON (c.service_date) c.service_date, c.arrival_delay_s AS delay
    FROM rail_calls c
    WHERE c.train_code = trip.train_code AND c.station_code = ANY($4)
      AND c.valid_arrival AND c.arrival_delay_s IS NOT NULL
      AND c.service_date >= trip.service_date - 60 AND c.service_date < trip.service_date
      AND greatest(5, extract(isodow FROM c.service_date)) =
          greatest(5, extract(isodow FROM trip.service_date))
      AND abs((extract(epoch FROM c.scheduled_arrival -
               (trip.arrival AT TIME ZONE 'Europe/Dublin')::time)::int + 129600) % 86400 - 43200) <= 900
    ORDER BY c.service_date DESC, c.stop_order
    LIMIT 20
) h
GROUP BY trip.ordinal
HAVING count(*) >= 5

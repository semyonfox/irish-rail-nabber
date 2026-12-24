-- psql -X -q -v ON_ERROR_STOP=1 -v day=2026-12-10 -f bus_observations.sql | gzip > 2026-12-10.csv.gz
BEGIN READ ONLY;
SET LOCAL statement_timeout = '120s';
SET LOCAL max_parallel_workers_per_gather = 0;
SET LOCAL TIME ZONE 'UTC';
COPY (
    SELECT feed_version_id, trip_instance_key, trip_id, route_id, stop_sequence, stop_id,
           schedule_relationship, trip_schedule_relationship, arrival_delay_seconds,
           departure_delay_seconds, extract(epoch FROM fetched_at) AS fetched
    FROM bus_stop_observations
    WHERE fetched_at >= :'day'::date + time '06:00'
      AND fetched_at < :'day'::date + time '20:00'
      AND service_date = :'day'::date AND trip_id IS NOT NULL AND stop_sequence IS NOT NULL
) TO STDOUT WITH (FORMAT CSV, HEADER);
COMMIT;

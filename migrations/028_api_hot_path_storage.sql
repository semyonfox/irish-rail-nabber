-- Hot-path index, remaining hypertable compression, and high-churn table tuning.
-- Safe to replay on every deploy against live production data.

CREATE INDEX IF NOT EXISTS idx_fetch_history_endpoint_success
    ON fetch_history (endpoint, fetched_at DESC)
    WHERE status = 'success';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM timescaledb_information.hypertables
        WHERE hypertable_name = 'bus_histogram_polls' AND compression_enabled
    ) THEN
        ALTER TABLE bus_histogram_polls SET (
            timescaledb.compress,
            timescaledb.compress_orderby = 'fetched_at DESC, feed_version_id',
            timescaledb.compress_chunk_time_interval = '7 days'
        );
    END IF;
END $$;

SELECT add_compression_policy('bus_histogram_polls', INTERVAL '7 days',
    if_not_exists => TRUE);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_class
        WHERE oid = 'bus_vehicle_positions'::regclass
          AND reloptions @> ARRAY['autovacuum_vacuum_scale_factor=0.02', 'fillfactor=80']
    ) THEN
        ALTER TABLE bus_vehicle_positions SET (
            autovacuum_vacuum_scale_factor = 0.02,
            fillfactor = 80
        );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_class
        WHERE oid = 'api_daily_usage'::regclass
          AND reloptions @> ARRAY['autovacuum_vacuum_scale_factor=0.02', 'fillfactor=70']
    ) THEN
        ALTER TABLE api_daily_usage SET (
            autovacuum_vacuum_scale_factor = 0.02,
            fillfactor = 70
        );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_class
        WHERE oid = 'fetch_schedules'::regclass
          AND reloptions @> ARRAY['autovacuum_vacuum_scale_factor=0.05', 'fillfactor=70']
    ) THEN
        ALTER TABLE fetch_schedules SET (
            autovacuum_vacuum_scale_factor = 0.05,
            fillfactor = 70
        );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_class
        WHERE oid = 'bus_stop_live'::regclass
          AND reloptions @> ARRAY['autovacuum_vacuum_scale_factor=0.02', 'fillfactor=80']
    ) THEN
        ALTER TABLE bus_stop_live SET (
            autovacuum_vacuum_scale_factor = 0.02,
            fillfactor = 80
        );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_class
        WHERE oid = 'bus_delay_samples'::regclass
          AND reloptions @> ARRAY['autovacuum_vacuum_scale_factor=0.02', 'fillfactor=80']
    ) THEN
        ALTER TABLE bus_delay_samples SET (
            autovacuum_vacuum_scale_factor = 0.02,
            fillfactor = 80
        );
    END IF;
END $$;

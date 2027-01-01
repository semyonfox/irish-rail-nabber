ALTER TABLE bus_trip_update_freshness ADD COLUMN IF NOT EXISTS trip_id TEXT;

DROP INDEX CONCURRENTLY IF EXISTS idx_bus_stop_times_stop;

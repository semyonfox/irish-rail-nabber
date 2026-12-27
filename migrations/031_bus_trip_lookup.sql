ALTER TABLE bus_trip_update_freshness ADD COLUMN IF NOT EXISTS trip_id TEXT;

CREATE INDEX IF NOT EXISTS bus_stop_timetable
    ON bus_stop_times (feed_version_id, stop_id, trip_id, stop_sequence)
    INCLUDE (arrival_seconds, departure_seconds);

DROP INDEX CONCURRENTLY IF EXISTS idx_bus_stop_times_stop;

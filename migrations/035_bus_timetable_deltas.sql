SET lock_timeout = '2s';

-- a version can reuse an earlier full copy. its rows are the ones under timetable_base_id
-- whose range of versions includes it, so old running trips keep their own times
ALTER TABLE transit_feed_versions
    ADD COLUMN IF NOT EXISTS timetable_base_id BIGINT REFERENCES transit_feed_versions(id),
    ADD COLUMN IF NOT EXISTS timetable_changes BIGINT NOT NULL DEFAULT 0;

-- constant defaults, so existing rows aren't rewritten and apply to every version
ALTER TABLE bus_stop_times
    ADD COLUMN IF NOT EXISTS valid_from BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS valid_until BIGINT NOT NULL DEFAULT 9223372036854775807;
ALTER TABLE bus_shape_points
    ADD COLUMN IF NOT EXISTS valid_from BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS valid_until BIGINT NOT NULL DEFAULT 9223372036854775807;

-- one stop call can now have an old and a new row
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS bus_stop_times_versions
    ON bus_stop_times (feed_version_id, trip_id, stop_sequence, valid_from);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS bus_shape_points_versions
    ON bus_shape_points (feed_version_id, shape_id, shape_pt_sequence, valid_from);
-- replaces bus_stop_timetable from 031, which had no version range and would need the table too
CREATE INDEX CONCURRENTLY IF NOT EXISTS bus_stop_times_by_stop
    ON bus_stop_times (feed_version_id, stop_id, trip_id, stop_sequence)
    INCLUDE (arrival_seconds, departure_seconds, valid_from, valid_until);

-- a cancelled concurrent build leaves an invalid index that IF NOT EXISTS skips on retry
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM pg_index
        WHERE indexrelid IN ('bus_stop_times_versions'::regclass, 'bus_shape_points_versions'::regclass,
                             'bus_stop_times_by_stop'::regclass)
          AND NOT indisvalid
    ) THEN
        RAISE EXCEPTION 'invalid timetable index, drop the invalid index concurrently and retry';
    END IF;
END $$;

ALTER TABLE bus_shape_points DROP CONSTRAINT IF EXISTS bus_shape_points_pkey;

-- a trip added later isn't in the full copy's own bus_trips. the importer rejects a feed
-- whose stop times name a missing trip or stop before it writes anything
ALTER TABLE bus_stop_times
    DROP CONSTRAINT IF EXISTS bus_stop_times_pkey,
    DROP CONSTRAINT IF EXISTS bus_stop_times_feed_version_id_trip_id_fkey,
    DROP CONSTRAINT IF EXISTS bus_stop_times_feed_version_id_stop_id_fkey;

DROP INDEX CONCURRENTLY IF EXISTS bus_stop_timetable;

-- plain joins, so PostgreSQL can still look up one trip or stop by index through them
CREATE OR REPLACE VIEW bus_timetable_stop_times AS
SELECT v.id AS feed_version_id, s.trip_id, s.stop_sequence, s.stop_id, s.arrival_seconds, s.departure_seconds
FROM transit_feed_versions v
JOIN bus_stop_times s ON s.feed_version_id = COALESCE(v.timetable_base_id, v.id)
    AND s.valid_from <= v.id AND s.valid_until > v.id;

CREATE OR REPLACE VIEW bus_timetable_shape_points AS
SELECT v.id AS feed_version_id, p.shape_id, p.shape_pt_sequence, p.shape_pt_lat, p.shape_pt_lon, p.shape_dist_traveled
FROM transit_feed_versions v
JOIN bus_shape_points p ON p.feed_version_id = COALESCE(v.timetable_base_id, v.id)
    AND p.valid_from <= v.id AND p.valid_until > v.id;

RESET lock_timeout;

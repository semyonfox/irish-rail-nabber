ALTER TABLE transit_feed_versions
    ADD COLUMN IF NOT EXISTS calendar_start DATE,
    ADD COLUMN IF NOT EXISTS calendar_end DATE;

CREATE TABLE IF NOT EXISTS bus_service_dates (
    feed_version_id BIGINT NOT NULL REFERENCES transit_feed_versions(id) ON DELETE CASCADE,
    service_id TEXT NOT NULL,
    service_date DATE NOT NULL,
    PRIMARY KEY (feed_version_id, service_id, service_date)
);

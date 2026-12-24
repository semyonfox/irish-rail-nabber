BEGIN;
SET LOCAL lock_timeout = '2s';

CREATE TABLE IF NOT EXISTS rail_backfill_calls (
    run_id UUID NOT NULL,
    train_code TEXT NOT NULL,
    train_date DATE NOT NULL,
    location_code TEXT NOT NULL,
    location_full_name TEXT,
    location_order INTEGER NOT NULL,
    location_type CHAR(1) NOT NULL,
    train_origin TEXT,
    train_destination TEXT,
    scheduled_arrival TIME,
    scheduled_departure TIME,
    expected_arrival TIME CHECK (expected_arrival IS NULL),
    expected_departure TIME CHECK (expected_departure IS NULL),
    actual_arrival TIME,
    actual_departure TIME,
    auto_arrival BOOLEAN NOT NULL,
    auto_departure BOOLEAN NOT NULL,
    stop_type CHAR(1) CHECK (stop_type IS NULL),
    fetched_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (train_date, train_code, location_order),
    CHECK (actual_arrival IS NOT NULL OR actual_departure IS NOT NULL)
);

COMMIT;

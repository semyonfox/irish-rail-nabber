CREATE TABLE IF NOT EXISTS rail_timetable_calls (
    service_date DATE NOT NULL,
    train_code TEXT NOT NULL,
    trip_id TEXT NOT NULL,
    stop_order INT NOT NULL,
    station_code TEXT NOT NULL REFERENCES stations(station_code),
    arrival TIMESTAMPTZ NOT NULL,
    departure TIMESTAMPTZ NOT NULL,
    headsign TEXT,
    PRIMARY KEY (service_date, trip_id, stop_order),
    CHECK (arrival <= departure)
);

CREATE INDEX IF NOT EXISTS rail_timetable_departures
    ON rail_timetable_calls (station_code, departure);

CREATE TABLE IF NOT EXISTS rail_timetable_import (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    etag TEXT,
    last_modified TEXT,
    sha256 TEXT NOT NULL,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    feed_start DATE NOT NULL,
    feed_end DATE NOT NULL,
    window_start DATE NOT NULL,
    window_end DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS rail_trip_cancellations (
    service_date DATE NOT NULL,
    trip_id TEXT NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL,
    last_seen TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (service_date, trip_id)
);

CREATE TABLE IF NOT EXISTS rail_calls (
    service_date DATE NOT NULL,
    train_code TEXT NOT NULL,
    stop_order INT NOT NULL,
    station_code TEXT NOT NULL,
    scheduled_arrival TIME,
    scheduled_departure TIME,
    actual_arrival TIME,
    actual_departure TIME,
    arrival_delay_s INT,
    departure_delay_s INT,
    auto_arrival BOOLEAN NOT NULL,
    valid_arrival BOOLEAN NOT NULL,
    PRIMARY KEY (service_date, train_code, stop_order)
);

CREATE INDEX IF NOT EXISTS rail_calls_usual
    ON rail_calls (train_code, station_code, service_date DESC)
    WHERE valid_arrival;

CREATE TABLE IF NOT EXISTS rail_call_rollup_days (
    service_date DATE PRIMARY KEY,
    calls INT NOT NULL,
    logic INT NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

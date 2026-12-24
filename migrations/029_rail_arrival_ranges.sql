CREATE TABLE IF NOT EXISTS rail_arrival_ranges (
    train_code TEXT NOT NULL,
    from_code TEXT NOT NULL,
    to_code TEXT NOT NULL,
    changes_s INTEGER[] NOT NULL,
    runs INTEGER NOT NULL CHECK (runs BETWEEN 30 AND 60 AND runs = cardinality(changes_s)),
    PRIMARY KEY (train_code, from_code, to_code)
);

CREATE TABLE IF NOT EXISTS rail_range_scores (
    service_date DATE NOT NULL,
    service TEXT NOT NULL,
    predictions INTEGER NOT NULL,
    covered INTEGER NOT NULL DEFAULT 0,
    late_covered INTEGER NOT NULL DEFAULT 0,
    history_error_s BIGINT NOT NULL,
    estimate_error_s BIGINT NOT NULL,
    unchanged_error_s BIGINT NOT NULL,
    misses_s INTEGER[] NOT NULL,
    late_misses_s INTEGER[] NOT NULL,
    PRIMARY KEY (service_date, service)
);

CREATE TABLE IF NOT EXISTS rail_range_days (
    service_date DATE PRIMARY KEY,
    scored_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS rail_range_model (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    through_date DATE NOT NULL,
    targets TEXT[] NOT NULL,
    services TEXT[] NOT NULL,
    padding_s INTEGER NOT NULL,
    late_padding_s INTEGER NOT NULL
);

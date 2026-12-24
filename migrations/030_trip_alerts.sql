CREATE TABLE IF NOT EXISTS rail_push_subscribers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    token_hash BYTEA NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    endpoint TEXT NOT NULL UNIQUE CHECK (octet_length(endpoint) BETWEEN 1 AND 2048),
    p256dh BYTEA NOT NULL CHECK (octet_length(p256dh) = 65 AND get_byte(p256dh, 0) = 4),
    auth_secret BYTEA NOT NULL CHECK (octet_length(auth_secret) = 16),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS rail_trip_alerts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscriber_id UUID NOT NULL REFERENCES rail_push_subscribers(id),
    from_codes TEXT[] NOT NULL CHECK (cardinality(from_codes) BETWEEN 1 AND 2),
    to_codes TEXT[] NOT NULL CHECK (cardinality(to_codes) BETWEEN 1 AND 2),
    days INT[] NOT NULL CHECK (cardinality(days) BETWEEN 1 AND 7 AND days <@ ARRAY[1,2,3,4,5,6,7]),
    starts_at TIME NOT NULL,
    ends_at TIME NOT NULL,
    min_delay_minutes INT NOT NULL CHECK (min_delay_minutes BETWEEN 1 AND 180),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (starts_at <> ends_at AND NOT (from_codes && to_codes)),
    UNIQUE (subscriber_id, from_codes, to_codes, days, starts_at, ends_at)
);

CREATE TABLE IF NOT EXISTS rail_trip_alert_log (
    id BIGSERIAL PRIMARY KEY,
    alert_id UUID NOT NULL,
    subscriber_id UUID NOT NULL,
    service_date DATE NOT NULL,
    train_code TEXT NOT NULL,
    decided_at TIMESTAMPTZ NOT NULL,
    decision TEXT NOT NULL,
    alert_number SMALLINT CHECK (alert_number BETWEEN 1 AND 3),
    scheduled_departure TIMESTAMPTZ NOT NULL,
    expected_departure TIMESTAMPTZ,
    delay_minutes INT,
    cancelled BOOLEAN NOT NULL,
    evidence JSONB NOT NULL,
    sent_at TIMESTAMPTZ,
    actual_departure TIMESTAMPTZ,
    actual_arrival TIMESTAMPTZ,
    actual_cancelled BOOLEAN,
    UNIQUE (subscriber_id, service_date, train_code, alert_number)
);

CREATE TABLE IF NOT EXISTS rail_push_subscribers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    token_hash BYTEA NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    kind TEXT NOT NULL CHECK (kind IN ('android', 'web')),
    endpoint TEXT NOT NULL UNIQUE CHECK (octet_length(endpoint) BETWEEN 1 AND 2048),
    p256dh BYTEA,
    auth_secret BYTEA,
    quiet_start TIME NOT NULL DEFAULT '22:00',
    quiet_end TIME NOT NULL DEFAULT '07:00',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (quiet_start <> quiet_end),
    CHECK ((kind = 'web' AND p256dh IS NOT NULL AND auth_secret IS NOT NULL
            AND octet_length(p256dh) = 65 AND get_byte(p256dh, 0) = 4 AND octet_length(auth_secret) = 16)
        OR (kind = 'android' AND p256dh IS NULL AND auth_secret IS NULL
            AND octet_length(endpoint) BETWEEN 32 AND 1024 AND endpoint ~ '^[A-Za-z0-9_:-]+$'))
);

CREATE TABLE IF NOT EXISTS rail_trip_alerts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscriber_id UUID NOT NULL REFERENCES rail_push_subscribers(id) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK (mode IN ('rail', 'bus')),
    from_codes TEXT[] NOT NULL CHECK (cardinality(from_codes) BETWEEN 1 AND 2),
    to_codes TEXT[] NOT NULL CHECK (cardinality(to_codes) BETWEEN 1 AND 2),
    days INT[] NOT NULL CHECK (cardinality(days) BETWEEN 1 AND 7 AND days <@ ARRAY[1,2,3,4,5,6,7]),
    starts_at TIME NOT NULL,
    ends_at TIME NOT NULL,
    min_delay_minutes INT NOT NULL CHECK (min_delay_minutes IN (5,10,15)),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (starts_at <> ends_at AND NOT (from_codes && to_codes)),
    UNIQUE (subscriber_id, mode, from_codes, to_codes, days, starts_at, ends_at)
);

CREATE TABLE IF NOT EXISTS rail_trip_alert_log (
    id BIGSERIAL PRIMARY KEY,
    alert_id UUID REFERENCES rail_trip_alerts(id) ON DELETE SET NULL,
    subscriber_id UUID REFERENCES rail_push_subscribers(id) ON DELETE SET NULL,
    mode TEXT NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('log', 'send')),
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
    claimed_at TIMESTAMPTZ,
    retry_at TIMESTAMPTZ,
    retried_at TIMESTAMPTZ,
    sent_at TIMESTAMPTZ,
    UNIQUE (subscriber_id, mode, service_date, train_code, alert_number)
);

CREATE INDEX IF NOT EXISTS trip_alert_latest ON rail_trip_alert_log (alert_id, service_date, train_code, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS trip_alert_pending
    ON rail_trip_alert_log (subscriber_id, mode, service_date, train_code)
    WHERE stage='send' AND claimed_at IS NULL AND decision IN ('delayed','delay_increased','cancelled');
CREATE INDEX IF NOT EXISTS trip_alert_claims ON rail_trip_alert_log (claimed_at) WHERE claimed_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS trip_alert_retries ON rail_trip_alert_log (retried_at) WHERE retried_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS trip_alert_due ON rail_trip_alert_log (retry_at) WHERE retry_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS trip_alert_retention ON rail_trip_alert_log (decided_at);

CREATE TABLE IF NOT EXISTS trip_alert_checks (
    mode TEXT PRIMARY KEY,
    last_checked TIMESTAMPTZ NOT NULL,
    healthy BOOLEAN NOT NULL,
    resume_after TIMESTAMPTZ,
    blocked_until TIMESTAMPTZ
);

ALTER TABLE bus_trip_update_freshness
    ADD COLUMN IF NOT EXISTS trip_id TEXT,
    ADD COLUMN IF NOT EXISTS service_date DATE;

CREATE TABLE IF NOT EXISTS trip_alert_silent_checks (
    checked_at TIMESTAMPTZ PRIMARY KEY
);

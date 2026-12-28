CREATE TABLE IF NOT EXISTS devices (
    device_id         text PRIMARY KEY,
    last_seen         timestamptz NOT NULL,
    latest_event_time timestamptz,
    latest_seq        bigint,
    soc               double precision,
    temp_c            double precision,
    lat               double precision,
    lon               double precision,
    hot_streak        integer NOT NULL DEFAULT 0,
    streak_max        double precision
);

CREATE TABLE IF NOT EXISTS telemetry (
    device_id   text NOT NULL REFERENCES devices,
    seq         bigint NOT NULL,
    ts          timestamptz NOT NULL,  -- what the device claimed
    received_at timestamptz NOT NULL,  -- when the server got it
    event_time  timestamptz NOT NULL,  -- ts, or received_at if the clock is wrong
    clock_valid boolean NOT NULL,
    soc         double precision NOT NULL,
    temp_c      double precision NOT NULL,
    lat         double precision NOT NULL,
    lon         double precision NOT NULL,
    PRIMARY KEY (device_id, seq)
);
CREATE INDEX IF NOT EXISTS telemetry_history ON telemetry (device_id, event_time);
CREATE INDEX IF NOT EXISTS telemetry_arrival ON telemetry (device_id, received_at);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id   bigserial PRIMARY KEY,
    device_id  text NOT NULL REFERENCES devices,
    status     text NOT NULL CHECK (status IN ('open', 'closed')),
    opened_at  timestamptz NOT NULL,
    closed_at  timestamptz,
    max_temp_c double precision NOT NULL
);
-- At most one open alert per bus.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_alert ON alerts (device_id) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS rejected_messages (
    id          bigserial PRIMARY KEY,
    received_at timestamptz NOT NULL,
    device_id   text,
    reason      text NOT NULL,
    body        text NOT NULL
);

CREATE TABLE IF NOT EXISTS counters (
    name  text PRIMARY KEY,
    value bigint NOT NULL
);


-- Airfare index schema (PostgreSQL 13+). Idempotent: safe to run on every startup.

CREATE TABLE IF NOT EXISTS tracked_routes (
    id               SERIAL PRIMARY KEY,
    origin           CHAR(3)  NOT NULL,
    dest             CHAR(3)  NOT NULL,
    -- travel dates to track, as offsets from today (e.g. {1,7,30})
    days_ahead       INT[]    NOT NULL DEFAULT '{7}',
    refresh_minutes  INT      NOT NULL DEFAULT 60 CHECK (refresh_minutes >= 5),
    active           BOOLEAN  NOT NULL DEFAULT TRUE,
    is_favorite      BOOLEAN  NOT NULL DEFAULT FALSE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (origin, dest),
    CHECK (origin <> dest)
);

-- Migration: add favourite support to existing databases.
ALTER TABLE tracked_routes
ADD COLUMN IF NOT EXISTS is_favorite BOOLEAN NOT NULL DEFAULT FALSE;

-- One orchestrator job for one (route, travel date).
CREATE TABLE IF NOT EXISTS scrape_runs (
    id             UUID PRIMARY KEY,
    origin         CHAR(3) NOT NULL,
    dest           CHAR(3) NOT NULL,
    travel_date    DATE    NOT NULL,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    status         TEXT NOT NULL DEFAULT 'running'
                   CHECK (status IN ('running', 'ok', 'partial', 'failed')),
    fallback_used  BOOLEAN NOT NULL DEFAULT FALSE,
    accepted       INT NOT NULL DEFAULT 0,
    rejected       INT NOT NULL DEFAULT 0,
    workers        JSONB NOT NULL DEFAULT '[]',
    error          TEXT
);
CREATE INDEX IF NOT EXISTS scrape_runs_route_idx
ON scrape_runs (origin, dest, travel_date, started_at DESC);

-- Validated fares. provider = 'scraper' | 'api' | 'demo'.
CREATE TABLE IF NOT EXISTS fare_observations (
    id            BIGSERIAL PRIMARY KEY,
    run_id        UUID NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
    observed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    origin        CHAR(3) NOT NULL,
    dest          CHAR(3) NOT NULL,
    travel_date   DATE    NOT NULL,
    source        TEXT    NOT NULL,
    provider      TEXT    NOT NULL,
    flight_no     TEXT    NOT NULL,
    departure     TIME    NOT NULL,
    arrival       TIME    NOT NULL,
    fare_inr      INT     NOT NULL CHECK (fare_inr > 0),
    raw_summary   TEXT
);
CREATE INDEX IF NOT EXISTS fare_obs_route_time_idx
ON fare_observations (origin, dest, travel_date, observed_at DESC);
CREATE INDEX IF NOT EXISTS fare_obs_time_idx
ON fare_observations (observed_at DESC);
CREATE INDEX IF NOT EXISTS fare_obs_run_idx
ON fare_observations (run_id);

-- Rows the validator refused, kept for debugging scraper regressions.
CREATE TABLE IF NOT EXISTS rejected_observations (
    id          BIGSERIAL PRIMARY KEY,
    run_id      UUID NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
    reason      TEXT NOT NULL,
    payload     JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS rejected_run_idx
ON rejected_observations (run_id);

-- Periodic snapshots of the headline AeroIndex.
CREATE TABLE IF NOT EXISTS index_points (
    ts        TIMESTAMPTZ PRIMARY KEY,
    value     NUMERIC(10, 2) NOT NULL,
    n_routes  INT NOT NULL
);


CREATE TABLE IF NOT EXISTS favorite_route_dates (
    id              SERIAL PRIMARY KEY,
    origin          CHAR(3) NOT NULL,
    dest            CHAR(3) NOT NULL,
    travel_date     DATE NOT NULL,
    refresh_minutes INT NOT NULL DEFAULT 60
                    CHECK (refresh_minutes >= 5),
    active          BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (origin, dest, travel_date),
    CHECK (origin <> dest)
);

CREATE INDEX IF NOT EXISTS favorite_route_dates_active_idx
ON favorite_route_dates (active, travel_date);
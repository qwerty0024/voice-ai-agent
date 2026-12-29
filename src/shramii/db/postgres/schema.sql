-- Shramii AI-Powered Multi-Agent Voice System
-- Phase 1 PostgreSQL Schema (Source of Truth for Bookings & Scheduling)
--
-- Scheduling assumption:
--   Every technician has exactly 4 fixed daily appointment slots:
--     SLOT_1: 09:00 - 11:00
--     SLOT_2: 11:30 - 13:30
--     SLOT_3: 14:30 - 16:30
--     SLOT_4: 17:00 - 19:00

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. Customers
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS customers (
    customer_id            TEXT PRIMARY KEY,
    full_name              TEXT NOT NULL,
    phone_number           TEXT NOT NULL UNIQUE,
    preferred_language     TEXT NOT NULL DEFAULT 'en'
                           CHECK (preferred_language IN ('en', 'hi', 'hinglish', 'mr', 'ta', 'te', 'kn', 'bn', 'other')),
    service_zone           TEXT NOT NULL
                           CHECK (service_zone IN ('North', 'South', 'East', 'West', 'Central')),
    address_line           TEXT NOT NULL,
    do_not_call            BOOLEAN NOT NULL DEFAULT FALSE,
    do_not_call_updated_at TIMESTAMPTZ,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_customers_do_not_call
    ON customers (do_not_call)
    WHERE do_not_call = TRUE;

-- ---------------------------------------------------------------------------
-- 2. Technicians
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS technicians (
    technician_id   TEXT PRIMARY KEY,
    full_name       TEXT NOT NULL,
    phone_number    TEXT NOT NULL UNIQUE,
    skills          TEXT[] NOT NULL CHECK (array_length(skills, 1) >= 1),
    service_zones   TEXT[] NOT NULL CHECK (array_length(service_zones, 1) >= 1),
    max_daily_slots INTEGER NOT NULL DEFAULT 4 CHECK (max_daily_slots = 4),
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ---------------------------------------------------------------------------
-- 3. Visits (Service Appointments)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS visits (
    visit_id        TEXT PRIMARY KEY,
    customer_id     TEXT NOT NULL REFERENCES customers (customer_id) ON DELETE RESTRICT,
    technician_id   TEXT REFERENCES technicians (technician_id) ON DELETE RESTRICT,
    appliance_type  TEXT NOT NULL,
    issue_summary   TEXT NOT NULL,
    scheduled_date  DATE NOT NULL,
    slot_code       TEXT NOT NULL
                    CHECK (slot_code IN ('SLOT_1', 'SLOT_2', 'SLOT_3', 'SLOT_4')),
    visit_status    TEXT NOT NULL DEFAULT 'scheduled'
                    CHECK (visit_status IN (
                        'scheduled',
                        'confirmed',
                        'held',
                        'cancelled',
                        'completed'
                    )),
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_visits_customer_id
    ON visits (customer_id);

CREATE INDEX IF NOT EXISTS idx_visits_date_status
    ON visits (scheduled_date, visit_status);

-- ---------------------------------------------------------------------------
-- 4. Schedules (Authoritative Technician-Slot Booking Ledger)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schedules (
    schedule_id      BIGSERIAL PRIMARY KEY,
    technician_id    TEXT NOT NULL REFERENCES technicians (technician_id) ON DELETE RESTRICT,
    scheduled_date   DATE NOT NULL,
    slot_code        TEXT NOT NULL
                     CHECK (slot_code IN ('SLOT_1', 'SLOT_2', 'SLOT_3', 'SLOT_4')),
    visit_id         TEXT NOT NULL REFERENCES visits (visit_id) ON DELETE RESTRICT,
    schedule_status  TEXT NOT NULL DEFAULT 'booked'
                     CHECK (schedule_status IN ('booked', 'held', 'in_progress', 'completed', 'cancelled', 'released')),
    assigned_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    released_at      TIMESTAMPTZ,
    CONSTRAINT chk_schedules_released_at
        CHECK (
            (schedule_status IN ('cancelled', 'released') AND released_at IS NOT NULL)
            OR (schedule_status NOT IN ('cancelled', 'released'))
        )
);

-- Core double-booking guard:
-- A technician can have AT MOST ONE active or completed booking per (date, slot_code).
-- Completed visits permanently retain their historical slot so they cannot be
-- accidentally reassigned to another customer.
-- Cancelled/released rows remain for audit history without blocking slot reuse.
CREATE UNIQUE INDEX IF NOT EXISTS uq_schedules_active_technician_slot
    ON schedules (technician_id, scheduled_date, slot_code)
    WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed');

-- A single visit can hold AT MOST ONE active or completed technician slot at a time.
CREATE UNIQUE INDEX IF NOT EXISTS uq_schedules_active_visit
    ON schedules (visit_id)
    WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed');

CREATE INDEX IF NOT EXISTS idx_schedules_lookup_date
    ON schedules (scheduled_date, technician_id, schedule_status);

-- ---------------------------------------------------------------------------
-- 5. Waiting List
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS waiting_list (
    waiting_id             TEXT PRIMARY KEY,
    customer_id            TEXT NOT NULL REFERENCES customers (customer_id) ON DELETE RESTRICT,
    appliance_type         TEXT NOT NULL,
    issue_summary          TEXT NOT NULL,
    preferred_date         DATE NOT NULL,
    preferred_slot_code    TEXT
                           CHECK (preferred_slot_code IS NULL OR preferred_slot_code IN ('SLOT_1', 'SLOT_2', 'SLOT_3', 'SLOT_4')),
    priority               TEXT NOT NULL DEFAULT 'normal'
                           CHECK (priority IN ('urgent', 'high', 'normal', 'low')),
    waiting_status         TEXT NOT NULL DEFAULT 'waiting'
                           CHECK (waiting_status IN ('waiting', 'offered', 'promoted', 'expired', 'cancelled')),
    assigned_visit_id      TEXT REFERENCES visits (visit_id) ON DELETE SET NULL,
    offered_technician_id  TEXT REFERENCES technicians (technician_id) ON DELETE SET NULL,
    offered_date           DATE,
    offered_slot_code      TEXT
                           CHECK (offered_slot_code IS NULL OR offered_slot_code IN ('SLOT_1', 'SLOT_2', 'SLOT_3', 'SLOT_4')),
    offer_expires_at       TIMESTAMPTZ,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_waiting_list_offer_fields
        CHECK (
            waiting_status <> 'offered'
            OR (
                offered_technician_id IS NOT NULL
                AND offered_date IS NOT NULL
                AND offered_slot_code IS NOT NULL
                AND offer_expires_at IS NOT NULL
            )
        )
);

-- Idempotent column upgrades for databases initialized before offer reservations were added.
ALTER TABLE waiting_list ADD COLUMN IF NOT EXISTS offered_technician_id TEXT REFERENCES technicians (technician_id) ON DELETE SET NULL;
ALTER TABLE waiting_list ADD COLUMN IF NOT EXISTS offered_date DATE;
ALTER TABLE waiting_list ADD COLUMN IF NOT EXISTS offered_slot_code TEXT;
ALTER TABLE waiting_list ADD COLUMN IF NOT EXISTS offer_expires_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_waiting_list_queue
    ON waiting_list (waiting_status, preferred_date, priority, created_at);

CREATE INDEX IF NOT EXISTS idx_waiting_list_offer_expiry
    ON waiting_list (waiting_status, offer_expires_at)
    WHERE waiting_status = 'offered';

-- ---------------------------------------------------------------------------
-- 6. Call Responses (Deterministic Calling Workflow Event Log)
-- ---------------------------------------------------------------------------
-- Multiple response events (invalid keys, retries, timeouts, no-answer,
-- and final customer choice) may be recorded for a single call_id.
CREATE TABLE IF NOT EXISTS call_responses (
    response_id          BIGSERIAL PRIMARY KEY,
    call_id              TEXT NOT NULL,
    sequence_no          INTEGER NOT NULL DEFAULT 1 CHECK (sequence_no >= 1),
    visit_id             TEXT NOT NULL REFERENCES visits (visit_id) ON DELETE RESTRICT,
    customer_id          TEXT NOT NULL REFERENCES customers (customer_id) ON DELETE RESTRICT,
    menu_option          TEXT
                         CHECK (menu_option IS NULL OR menu_option IN ('1', '2', '3', '4', '9', 'timeout', 'invalid')),
    response_type        TEXT NOT NULL
                         CHECK (response_type IN (
                             'confirm',
                             'reschedule',
                             'cancel',
                             'callback_requested',
                             'human_requested',
                             'do_not_call',
                             'no_answer',
                             'voicemail',
                             'invalid_input',
                             'retry',
                             'timeout'
                         )),
    language_detected    TEXT,
    transcript_mongo_id  TEXT,
    recorded_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_call_responses_call_id_recorded_at
    ON call_responses (call_id, recorded_at);

CREATE INDEX IF NOT EXISTS idx_call_responses_visit_id
    ON call_responses (visit_id, recorded_at DESC);

-- ---------------------------------------------------------------------------
-- Updated-at trigger helper for mutable tables
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_visits_updated_at ON visits;
CREATE TRIGGER trg_visits_updated_at
    BEFORE UPDATE ON visits
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

DROP TRIGGER IF EXISTS trg_waiting_list_updated_at ON waiting_list;
CREATE TRIGGER trg_waiting_list_updated_at
    BEFORE UPDATE ON waiting_list
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

COMMIT;

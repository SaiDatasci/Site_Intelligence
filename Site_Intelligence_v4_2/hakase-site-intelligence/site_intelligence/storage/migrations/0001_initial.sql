-- 0001_initial: Site Intelligence registry store.
--
-- Layers
--   raw          exact registry payloads (re-parse without re-fetching)
--   canonical    one row per trial + child tables (queryable projections);
--                trial.record_json holds the full canonical record (source of truth)
--   area         one row per (city_key, trial): the unit of every city metric
--   operations   ingestion runs, watermarks, data-quality issues
--
-- Conventions
--   * dates: ISO period start (YYYY-MM-DD) + *_precision (DAY | MONTH | YEAR)
--   * timestamps: ISO 8601 UTC text
--   * enums: the StrEnum values from site_intelligence.models.enums
--   * lists: JSON arrays in TEXT columns

-- ── Raw layer ──────────────────────────────────────────────────────────────
CREATE TABLE raw_record (
    registry         TEXT NOT NULL,
    registry_id      TEXT NOT NULL,
    payload_hash     TEXT NOT NULL,              -- sha256 of canonical JSON bytes
    fetched_at       TEXT NOT NULL,
    source_url       TEXT NOT NULL,
    channel          TEXT NOT NULL,
    adapter_version  TEXT NOT NULL,
    payload          BLOB NOT NULL,              -- zlib-compressed canonical JSON
    PRIMARY KEY (registry, registry_id, payload_hash)
);
CREATE INDEX ix_raw_record_fetched ON raw_record (registry, registry_id, fetched_at);

-- ── Canonical layer ────────────────────────────────────────────────────────
CREATE TABLE trial (
    trial_uid                     TEXT PRIMARY KEY,
    registry                      TEXT NOT NULL,
    registry_id                   TEXT NOT NULL,
    canonical_trial_id            TEXT,
    title                         TEXT,
    recruiting_now                TEXT NOT NULL,
    lifecycle                     TEXT NOT NULL,
    end_reason                    TEXT NOT NULL,
    status_raw                    TEXT,
    phases                        TEXT NOT NULL,   -- JSON array
    termination_category          TEXT,
    termination_reason_raw        TEXT,
    is_transition_trial           INTEGER,         -- NULL = unknown
    start_date                    TEXT,
    start_precision               TEXT,
    primary_completion_date       TEXT,
    primary_completion_precision  TEXT,
    completion_date               TEXT,
    completion_precision          TEXT,
    enrollment_count              INTEGER,
    enrollment_type               TEXT NOT NULL,
    lead_sponsor_name             TEXT,
    lead_sponsor_key              TEXT,
    lead_sponsor_class            TEXT,
    therapeutic_area_branches     TEXT NOT NULL,   -- JSON array of MeSH tree prefixes
    channel                       TEXT NOT NULL,
    source_url                    TEXT NOT NULL,
    retrieved_at                  TEXT NOT NULL,
    registry_last_updated         TEXT,
    adapter_version               TEXT NOT NULL,
    normalizer_version            TEXT NOT NULL,
    raw_payload_hash              TEXT NOT NULL,
    content_hash                  TEXT NOT NULL,   -- change detection (excludes retrieved_at)
    record_json                   TEXT NOT NULL,   -- full canonical TrialRecord
    first_seen_at                 TEXT NOT NULL,
    updated_at                    TEXT NOT NULL,
    UNIQUE (registry, registry_id)
);
CREATE INDEX ix_trial_status       ON trial (lifecycle, recruiting_now);
CREATE INDEX ix_trial_sponsor      ON trial (lead_sponsor_key);
CREATE INDEX ix_trial_start        ON trial (start_date);
CREATE INDEX ix_trial_canonical    ON trial (canonical_trial_id);

CREATE TABLE trial_secondary_id (
    trial_uid  TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    id_type    TEXT NOT NULL,
    id_value   TEXT NOT NULL,
    PRIMARY KEY (trial_uid, id_type, id_value)
);
CREATE INDEX ix_secondary_lookup ON trial_secondary_id (id_type, id_value);

CREATE TABLE trial_sponsor (
    trial_uid      TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    ordinal        INTEGER NOT NULL,
    name           TEXT NOT NULL,
    match_key      TEXT NOT NULL,
    sponsor_class  TEXT NOT NULL,
    class_source   TEXT NOT NULL,
    is_lead        INTEGER NOT NULL,
    PRIMARY KEY (trial_uid, ordinal)
);
CREATE INDEX ix_sponsor_key ON trial_sponsor (match_key);

CREATE TABLE trial_condition (
    trial_uid     TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    ordinal       INTEGER NOT NULL,
    raw_text      TEXT NOT NULL,
    match_tier    TEXT NOT NULL,
    mesh_ui       TEXT,
    mesh_label    TEXT,
    tree_numbers  TEXT NOT NULL,   -- JSON array
    PRIMARY KEY (trial_uid, ordinal)
);
CREATE INDEX ix_condition_mesh ON trial_condition (mesh_ui);

CREATE TABLE site (
    site_id          TEXT PRIMARY KEY,
    display_name     TEXT NOT NULL,
    city_normalized  TEXT NOT NULL,
    country_iso      TEXT NOT NULL,
    city_key         TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX ix_site_city ON site (city_key);

CREATE TABLE trial_location (
    location_uid            TEXT PRIMARY KEY,
    trial_uid               TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    ordinal                 INTEGER NOT NULL,
    location_class          TEXT NOT NULL,
    masking_reason          TEXT NOT NULL,
    facility_raw            TEXT,
    facility_normalized     TEXT,
    department              TEXT,
    address_line            TEXT,
    postcode                TEXT,
    city_raw                TEXT,
    city_normalized         TEXT,
    country_raw             TEXT,
    country_iso             TEXT,
    city_key                TEXT,
    recruiting_now          TEXT,
    lifecycle               TEXT,
    status_raw              TEXT,
    lat                     REAL,
    lon                     REAL,
    geo_precision           TEXT,
    geo_source              TEXT,
    site_id                 TEXT REFERENCES site (site_id),
    sponsor_label_mismatch  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_location_trial  ON trial_location (trial_uid);
CREATE INDEX ix_location_city   ON trial_location (city_key);
CREATE INDEX ix_location_site   ON trial_location (site_id);
CREATE INDEX ix_location_class  ON trial_location (location_class);

CREATE TABLE country_status (
    trial_uid                     TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    country_iso                   TEXT NOT NULL,
    recruiting_now                TEXT NOT NULL,
    lifecycle                     TEXT NOT NULL,
    end_reason                    TEXT NOT NULL,
    status_raw                    TEXT,
    planned_participants          INTEGER,
    site_count                    INTEGER,
    decision_date                 TEXT, decision_precision           TEXT,
    trial_start                   TEXT, trial_start_precision        TEXT,
    recruitment_start             TEXT, recruitment_start_precision  TEXT,
    recruitment_end               TEXT, recruitment_end_precision    TEXT,
    trial_end                     TEXT, trial_end_precision          TEXT,
    early_termination             TEXT, early_termination_precision  TEXT,
    PRIMARY KEY (trial_uid, country_iso)
);

CREATE TABLE trial_missing_field (
    trial_uid  TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    field      TEXT NOT NULL,
    reason     TEXT NOT NULL,
    detail     TEXT,
    PRIMARY KEY (trial_uid, field)
);

-- ── Area layer (city-level unit of count: one row per city per trial) ──────
CREATE TABLE area_trial (
    city_key                      TEXT NOT NULL,
    trial_uid                     TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    country_iso                   TEXT NOT NULL,
    named_location_count          INTEGER NOT NULL,
    masked_location_count         INTEGER NOT NULL,
    country_only_location_count   INTEGER NOT NULL,
    recruiting_now                TEXT NOT NULL,
    recruiting_source             TEXT NOT NULL,   -- LOCATION | COUNTRY | TRIAL
    lifecycle                     TEXT NOT NULL,
    phases                        TEXT NOT NULL,   -- JSON array
    start_date                    TEXT,
    start_precision               TEXT,
    lead_sponsor_key              TEXT,
    lead_sponsor_name             TEXT,
    lead_sponsor_class            TEXT,
    PRIMARY KEY (city_key, trial_uid)
);
CREATE INDEX ix_area_country  ON area_trial (country_iso);
CREATE INDEX ix_area_trial    ON area_trial (trial_uid);
CREATE INDEX ix_area_start    ON area_trial (start_date);
CREATE INDEX ix_area_sponsor  ON area_trial (lead_sponsor_key);

-- ── Operations ─────────────────────────────────────────────────────────────
CREATE TABLE ingestion_run (
    run_id             TEXT PRIMARY KEY,
    registry           TEXT NOT NULL,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    status             TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    watermark_before   TEXT,
    watermark_after    TEXT,
    records_fetched    INTEGER NOT NULL DEFAULT 0,
    records_new        INTEGER NOT NULL DEFAULT 0,
    records_updated    INTEGER NOT NULL DEFAULT 0,
    records_unchanged  INTEGER NOT NULL DEFAULT 0,
    records_failed     INTEGER NOT NULL DEFAULT 0,
    error_summary      TEXT
);
CREATE INDEX ix_run_registry ON ingestion_run (registry, status, finished_at);

CREATE TABLE data_quality_issue (
    issue_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT REFERENCES ingestion_run (run_id),
    registry     TEXT NOT NULL,
    registry_id  TEXT,
    trial_uid    TEXT,
    issue_type   TEXT NOT NULL,
    field        TEXT,
    detail       TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX ix_issue_type ON data_quality_issue (issue_type);
CREATE INDEX ix_issue_run  ON data_quality_issue (run_id);

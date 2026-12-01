-- migration 0008 — localized prevalence layers
--
-- Staged locally on purpose. Two reasons, both evidenced: (a) a live call would let a
-- saved runId render different numbers later, breaking the reproducibility that
-- data_version already guarantees for every other fact; (b) WHO GHO returned HTTP 500 on
-- every path tested (including /api/$metadata) when this was assessed, so a live
-- dependency is a liability, not a convenience.
--
-- THREE DEVIATIONS from the requested DDL, each because the requested shape cannot hold
-- the data the named sources actually publish:
--
--  1. mesh_cause_map PK is (mesh_ui, source_id), not (mesh_ui).
--     WHO GHE, IHME GBD and Eurostat use three different cause vocabularies — GHE cause
--     codes, GBD integer cause_ids and ICD-10 groupings respectively. One row per
--     descriptor can hold exactly one of them, so a single-column PK makes the
--     multi-source requirement in §2 unsatisfiable.
--
--  2. prevalence_estimate carries year / sex / age_group / metric in its key.
--     Without `year` the table holds one vintage per source and a second load silently
--     overwrites the first — no trend, and no way to pin a figure to a release. GBD and
--     GHE both publish age- and sex-stratified series; collapsing them to a single row
--     per country discards the stratification a feasibility reader needs.
--
--  3. prevalence_pct is accompanied by `metric`, not replaced by it.
--     GBD's native metric is rate per 100,000 and it also publishes counts; forcing
--     everything into a percent loses precision on rare diseases and is lossy to invert.
--     prevalence_pct stays as the convenience column the choropleth reads.
--
-- Uncertainty bounds are NOT optional in practice: a GBD point estimate without its
-- interval is false precision, and intervals in low-data countries are frequently ±40%.

CREATE TABLE prevalence_source (
    source_id       TEXT PRIMARY KEY,      -- 'WHO_GHE_2021' | 'IHME_GBD_2021' | 'EUROSTAT_HLTH'
    source_name     TEXT NOT NULL,
    release_vintage TEXT NOT NULL,         -- the publisher's own release label
    licence         TEXT NOT NULL,         -- recorded, never assumed: GBD is non-commercial
    source_url      TEXT NOT NULL,
    retrieved_at    TEXT NOT NULL          -- ISO-8601 UTC
);

CREATE TABLE mesh_cause_map (
    mesh_ui       TEXT NOT NULL,
    source_id     TEXT NOT NULL REFERENCES prevalence_source (source_id) ON DELETE CASCADE,
    cause_code    TEXT NOT NULL,           -- GHE cause code | GBD cause_id | ICD-10 group
    icd11_code    TEXT,                    -- stored verbatim; ICD-11 is CC BY-ND, no adaptation
    match_tier    TEXT NOT NULL,           -- EXACT | BROADER | NARROWER | MANUAL
    decided_by    TEXT,                    -- reviewable, like site_merge_decision
    decided_at    TEXT,
    PRIMARY KEY (mesh_ui, source_id)
);

CREATE TABLE prevalence_estimate (
    source_id      TEXT NOT NULL REFERENCES prevalence_source (source_id) ON DELETE CASCADE,
    mesh_ui        TEXT NOT NULL,
    country_iso    TEXT NOT NULL,          -- ISO alpha-2, the vocabulary trial_location uses
    year           INTEGER NOT NULL,
    sex            TEXT NOT NULL DEFAULT 'BOTH',       -- BOTH | MALE | FEMALE
    age_group      TEXT NOT NULL DEFAULT 'ALL_AGES',
    metric         TEXT NOT NULL DEFAULT 'PERCENT',    -- PERCENT | RATE_PER_100K | NUMBER
    prevalence_pct REAL,                   -- NULL when metric is not PERCENT
    value          REAL NOT NULL,          -- the figure in `metric` units
    lower_bound    REAL,
    upper_bound    REAL,
    PRIMARY KEY (source_id, mesh_ui, country_iso, year, sex, age_group, metric)
);

CREATE INDEX IF NOT EXISTS ix_prevalence_lookup
    ON prevalence_estimate (mesh_ui, country_iso, year DESC);
CREATE INDEX IF NOT EXISTS ix_prevalence_source
    ON prevalence_estimate (source_id, mesh_ui);
CREATE INDEX IF NOT EXISTS ix_mesh_cause_map_cause
    ON mesh_cause_map (source_id, cause_code);

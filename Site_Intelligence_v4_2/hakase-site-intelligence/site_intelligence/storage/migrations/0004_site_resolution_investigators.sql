-- 0004_site_resolution_investigators
--
-- Site entity resolution: many site records (spelling, language, site-number and
-- department variants) map to one canonical site. Decisions taken in the review
-- queue are keyed by NAME KEYS, not site IDs, so they survive reprocessing.
ALTER TABLE site ADD COLUMN name_key TEXT;
ALTER TABLE site ADD COLUMN canonical_site_id TEXT;
ALTER TABLE site ADD COLUMN resolution TEXT;          -- SELF | AUTO_NAME | AUTO_INSTITUTE | MANUAL
CREATE INDEX ix_site_canonical ON site (canonical_site_id);

CREATE TABLE site_merge_decision (
    city_key    TEXT NOT NULL,
    key_a       TEXT NOT NULL,       -- name keys, key_a < key_b
    key_b       TEXT NOT NULL,
    decision    TEXT NOT NULL CHECK (decision IN ('APPROVE', 'REJECT')),
    decided_at  TEXT NOT NULL,
    note        TEXT,
    PRIMARY KEY (city_key, key_a, key_b)
);

CREATE TABLE site_merge_candidate (     -- rebuilt on every resolution pass
    city_key  TEXT NOT NULL,
    site_a    TEXT NOT NULL,
    site_b    TEXT NOT NULL,
    key_a     TEXT NOT NULL,
    key_b     TEXT NOT NULL,
    shared    TEXT NOT NULL,             -- shared distinguishing words
    reason    TEXT NOT NULL,
    PRIMARY KEY (site_a, site_b)
);

-- Investigators: names, roles and affiliations only. Contact details (personal data)
-- are deliberately not stored in any queryable table.
CREATE TABLE trial_investigator (
    trial_uid         TEXT NOT NULL REFERENCES trial (trial_uid) ON DELETE CASCADE,
    ordinal           INTEGER NOT NULL,
    name              TEXT NOT NULL,
    name_key          TEXT NOT NULL,
    role              TEXT NOT NULL,
    affiliation       TEXT,
    location_ordinal  INTEGER,
    site_id           TEXT,
    orcid             TEXT,
    PRIMARY KEY (trial_uid, ordinal)
);
CREATE INDEX ix_investigator_key ON trial_investigator (name_key);

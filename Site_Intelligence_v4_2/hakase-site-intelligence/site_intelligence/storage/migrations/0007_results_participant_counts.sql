-- migration 0007 — posted-results participant counts
-- trial.record_json already round-trips the new Enrollment fields, so the API needs no
-- column. These exist so reporting and feasibility SQL can filter and aggregate without
-- parsing JSON, mirroring how enrollment_count / enrollment_type are already denormalised.
--
-- Populated by `python main.py ingest reprocess` (no network): the participant-flow data
-- is already in raw_record for 403 of 2,551 stored CT.gov payloads (15.8%).

ALTER TABLE trial ADD COLUMN completed_participants_count INTEGER;  -- NULL = no results posted
ALTER TABLE trial ADD COLUMN completed_period_count       INTEGER;  -- >1 = the count is stage 1 only

CREATE INDEX IF NOT EXISTS ix_trial_results_posted
    ON trial (completed_participants_count)
    WHERE completed_participants_count IS NOT NULL;

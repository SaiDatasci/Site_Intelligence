-- migration 0006 — initiation and staleness flags
-- REVISED against storage/migrations/0001_initial.sql: the table is `trial`, not `trial_fact`.
-- It already has lifecycle, end_reason, start_date, start_precision, primary_completion_date,
-- recruiting_now and registry_last_updated; what is missing is the ACTUAL/ESTIMATED flag.
-- 14.9% of CT.gov industry interventional trials (2021+) carry an ESTIMATED start date and
-- 2,824 of those are already in the past, so a date test cannot tell them from real starts.

ALTER TABLE trial ADD COLUMN start_date_type               TEXT;  -- ACTUAL | ESTIMATED | NULL
ALTER TABLE trial ADD COLUMN primary_completion_date_type  TEXT;
ALTER TABLE trial ADD COLUMN completion_date_type          TEXT;

CREATE INDEX IF NOT EXISTS ix_trial_initiation
    ON trial (lifecycle, end_reason, start_date_type, start_date);
CREATE INDEX IF NOT EXISTS ix_trial_staleness
    ON trial (recruiting_now, registry_last_updated, primary_completion_date);

-- Conservative backfill for rows ingested before this migration: a status that confirms the
-- trial opened implies an ACTUAL start.  Everything else stays NULL (unknown) and the
-- initiation gate falls back to the status test.
UPDATE trial
   SET start_date_type = 'ACTUAL'
 WHERE start_date_type IS NULL
   AND lifecycle IN ('ONGOING', 'HALTED', 'ENDED')
   AND end_reason <> 'WITHDRAWN';

-- Ingestion (ctgov adapter): protocolSection.statusModule.startDateStruct.type
--                            protocolSection.statusModule.primaryCompletionDateStruct.type
-- CTIS has no equivalent flag; leave NULL and let lifecycle / end_reason carry the decision.

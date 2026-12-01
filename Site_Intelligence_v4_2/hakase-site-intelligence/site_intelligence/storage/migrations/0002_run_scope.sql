-- 0002_run_scope: watermarks are tracked per (registry, scope).
-- A scoped run (e.g. only Alzheimer trials) must not move the watermark used by
-- other scopes. '' = the whole registry.
ALTER TABLE ingestion_run ADD COLUMN scope TEXT NOT NULL DEFAULT '';
DROP INDEX ix_run_registry;
CREATE INDEX ix_run_registry_scope ON ingestion_run (registry, scope, status, finished_at);

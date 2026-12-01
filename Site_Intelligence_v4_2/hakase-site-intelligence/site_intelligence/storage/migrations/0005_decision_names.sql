-- 0005_decision_names: review decisions also store the raw site names, so that a change
-- to the site-name rules (which changes name keys) never loses a decision: keys are
-- re-derived from these names under the current rules at every resolution pass.
ALTER TABLE site_merge_decision ADD COLUMN name_a TEXT;
ALTER TABLE site_merge_decision ADD COLUMN name_b TEXT;

-- Backfill existing decisions from the site records that carry the (old) keys. This runs
-- before any reprocessing, while site.name_key still holds the keys the decisions were made on.
UPDATE site_merge_decision
SET name_a = (SELECT s.display_name FROM site s
              WHERE s.city_key = site_merge_decision.city_key AND s.name_key = site_merge_decision.key_a
              ORDER BY s.site_id LIMIT 1),
    name_b = (SELECT s.display_name FROM site s
              WHERE s.city_key = site_merge_decision.city_key AND s.name_key = site_merge_decision.key_b
              ORDER BY s.site_id LIMIT 1);

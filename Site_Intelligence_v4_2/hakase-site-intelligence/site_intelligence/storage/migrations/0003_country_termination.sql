-- 0003_country_termination: CTIS reports an early-termination reason per country
-- (e.g. "Sponsor Decision"). Stored so terminations for business reasons are not
-- held against the sites in that country.
ALTER TABLE country_status ADD COLUMN termination_category TEXT;
ALTER TABLE country_status ADD COLUMN termination_reason_raw TEXT;

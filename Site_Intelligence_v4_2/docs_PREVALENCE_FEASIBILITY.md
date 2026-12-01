# Disease Prevalence Panel — Feasibility Assessment

**Verdict: feasible, but not as a MeSH-keyed lookup and not as a direct frontend call.**
The blocking problem is not transport or UI, it is that no automated MeSH → epidemiological-cause
crosswalk exists in this system or in either candidate source. Budget the mapping, not the API
client.

## 0. What I could and could not verify

| Source | Status in this session |
|---|---|
| **WHO GHO OData** (`ghoapi.azureedge.net`) | Allowlisted on request and **reachable** — but returned **HTTP 500 on every path tested**, including `/api/Indicator`, `/api/Indicator?$top=3`, `/api/DIMENSION`, `/api/` and `/api/$metadata`. A 500 from the origin, not a proxy block. **I could not confirm the query surface empirically.** |
| **IHME GBD Results API** (`gbd-api.healthdata.org`) | Outside the allowlist; also behind registration, so unverifiable here regardless. |
| **IHME GHDx** (`ghdx.healthdata.org`) | Outside the allowlist. |
| **WHO ICD-11 API** (`id.who.int`) | Outside the allowlist; requires an OAuth2 client credential in any case. |

Everything below about request shapes is therefore **design-level and unverified**. Treat the
500s as data in their own right: an availability record that argues directly for the staging
architecture in §3.

## 1. The crosswalk problem — the actual blocker

Your pipeline keys indications on **MeSH**. Neither epidemiological source does.

* Stored corpus: **756 distinct MeSH descriptors** across 2,564 trials; the index carries
  **37,652 descriptors**.
* GBD publishes roughly **370 causes** in its hierarchy. WHO GHO publishes indicators, not
  diseases — many are behavioural or health-system measures with no disease key at all.
* `TrialRecord` already declares `icd11_code: str | None` with the note *"ICD-11 codes are stored
  exactly as published (CC BY-ND: no adaptation)"* — and it is populated for **0 of 2,564** trials.
  The slot exists; nothing fills it.

So the chain you need is `MeSH descriptor → ICD-10/11 → GBD cause` (or `→ GHO indicator`), and:

* **MeSH → ICD is many-to-many and lossy.** "Alzheimer Disease" (D000544) maps cleanly; "Cognitive
  Dysfunction" (D060825, your third most common condition) has no single ICD cause and no GBD cause
  at all. Several of your top indications will legitimately return *no* prevalence row.
* **The authoritative MeSH → ICD map is UMLS**, which requires a UMLS Metathesaurus licence (free,
  but per-user registration and redistribution restrictions). You cannot bundle it.
* **GBD causes are modelled estimates, not surveillance counts.** A GBD "prevalence" figure is a
  posterior from a Bayesian meta-regression over sparse inputs, with uncertainty intervals that are
  frequently ±40% in low-data countries. Presenting it beside a hard trial count invites a reader to
  treat both as measurements.

**Recommendation:** build a small, explicit, reviewable `mesh_ui → cause_key` table covering your
actual top indications (756 descriptors, of which perhaps 60–80 carry real trial volume), stored as
data with provenance, with a human-approved mapping workflow modelled on your existing
`site_merge_decision` pattern. Do not attempt automated mapping across 37,652 descriptors.

## 2. Licensing — decide before building

| Source | Terms |
|---|---|
| IHME GBD | Free for **non-commercial** use. A commercial product needs a separate IHME licence. This is a Site Intelligence Platform sold into pharma — assume commercial. |
| WHO GHO | CC BY-4.0 in general; attribution required. |
| WHO ICD-11 | **CC BY-ND** — no derivative works. Your own code comment already records this. You may store and display codes; you may not publish an adapted or re-derived classification. |
| UMLS (for the crosswalk) | Licence + per-user registration; redistribution of the mapping is restricted. |

The ND clause on ICD-11 and the commercial clause on GBD are the two that can stop a release. Get
them cleared before engineering time goes in.

## 3. Pipeline integration — backend staging vs direct frontend calls

| Dimension | **Backend staging (recommended)** | Frontend direct-to-source |
|---|---|---|
| Availability | Survives source outages — exactly the failure I hit: WHO GHO returned 500 on every path during this assessment. Last-known-good rows keep rendering. | A source outage blanks the panel for every user, with no fallback. |
| Latency | Single local join; the panel renders with the map. | Per-view round trip to a third party, uncached, on every map render. |
| Rate limits & keys | One scheduled job, one credential, server-side. | Every browser is a client; any key is exposed; IHME needs an authenticated call the browser cannot make safely. |
| Reproducibility | A run's prevalence figures are pinned by `data_version`, so a saved `runId` renders identically next quarter. **This is the deciding argument.** Your `cache_key` already hashes `data_version`; staged rows extend that guarantee. | Figures silently change under a saved run id when the source revises its estimates. A feasibility pack exported in March no longer reproduces in June. |
| Provenance & audit | Rows carry source, release, retrieval timestamp and uncertainty interval, like every other fact in this schema. | Nothing is recorded; the number on screen cannot be reconstructed. |
| CORS | Not applicable. | WHO GHO sends permissive CORS; IHME does not — direct browser calls to GBD will fail outright. |
| Licensing posture | One attributable, auditable copy with terms recorded alongside it. | Redistribution via the browser is harder to characterise and to defend. |
| Update cadence fit | GBD publishes every 2–3 years; GHO irregularly. A nightly or weekly job is wildly sufficient. | You pay a live network cost for data that changes less often than your own registry ingest. |
| Cost to build | Higher: new tables, a loader, a migration, a crosswalk review queue. | Lower initially; higher after the first outage and the first "why did this number change" ticket. |

**Verdict: stage it in the backend.** The reproducibility argument alone decides it — the platform's
value proposition is a defensible, re-runnable feasibility assessment, and a panel whose numbers
drift under a fixed `runId` undermines precisely that. A direct frontend call is defensible only for
a throwaway spike.

### Where it fits in the existing architecture

The layer boundaries already accommodate this without new concepts:

```
acquisition/epidemiology.py     new — paced HTTP client per source, retries, ETag/If-Modified-Since
registries/                     unchanged (registry = trial registry; epidemiology is not one)
normalization/terminology/      extend — mesh_ui → cause_key crosswalk, with match tier + provenance
storage/migrations/0008_*.sql   new — prevalence_source, prevalence_estimate, mesh_cause_map
aggregation/                    new rollup joining prevalence_estimate to the request's country set
delivery/contracts.py           new PrevalencePanel / PrevalenceRow models on RecommendResponse
api/routes/recommendations.py   unchanged endpoint; the panel rides the existing response
```

Suggested table grain, mirroring the conventions already in `0001_initial.sql`:

```sql
CREATE TABLE prevalence_source (
    source_key    TEXT PRIMARY KEY,   -- 'GBD_2021' | 'WHO_GHO'
    display_name  TEXT NOT NULL,
    release       TEXT NOT NULL,      -- the publisher's own release identifier
    licence       TEXT NOT NULL,      -- recorded, not assumed
    retrieved_at  TEXT NOT NULL,
    source_url    TEXT NOT NULL
);

CREATE TABLE mesh_cause_map (        -- reviewable, like site_merge_decision
    mesh_ui       TEXT NOT NULL,
    source_key    TEXT NOT NULL REFERENCES prevalence_source (source_key),
    cause_key     TEXT NOT NULL,     -- GBD cause id or GHO IndicatorCode
    match_tier    TEXT NOT NULL,     -- EXACT | BROADER | NARROWER | MANUAL
    decided_by    TEXT,
    decided_at    TEXT,
    PRIMARY KEY (mesh_ui, source_key, cause_key)
);

CREATE TABLE prevalence_estimate (
    source_key    TEXT NOT NULL REFERENCES prevalence_source (source_key),
    cause_key     TEXT NOT NULL,
    country_iso   TEXT NOT NULL,     -- ISO alpha-2, same vocabulary as trial_location
    year          INTEGER NOT NULL,
    sex           TEXT NOT NULL,     -- BOTH | MALE | FEMALE
    age_group     TEXT NOT NULL,     -- 'ALL_AGES' | GBD age-group id
    metric        TEXT NOT NULL,     -- RATE_PER_100K | NUMBER | PERCENT
    value         REAL NOT NULL,
    lower         REAL,              -- uncertainty interval — never discard it
    upper         REAL,
    PRIMARY KEY (source_key, cause_key, country_iso, year, sex, age_group, metric)
);
```

Two design rules worth fixing now: **store the uncertainty interval** (`lower`/`upper`) and render
it — a GBD point estimate without its interval is a false precision your users will act on; and
**key on `country_iso`**, the vocabulary `trial_location` and `countries.ts` already share, so the
join to the map needs no second country table.

### Query surfaces (unverified — see §0)

* **WHO GHO** is an OData v4 service: a flat `Indicator` catalogue of `{IndicatorCode,
  IndicatorName, Language}`, and one collection per indicator code filterable with
  `$filter=SpatialDim eq 'ESP' and TimeDim eq 2021`. Country keys are **ISO alpha-3**, so a
  2→3 mapping must join to your alpha-2 vocabulary. No authentication.
* **IHME GBD Results** is a POST query API taking numeric `cause_id`, `location_id`, `measure_id`,
  `metric_id`, `year`, `age_group_id`, `sex_id` — all IHME-internal integer ids, none of which are
  ISO or ICD, so a second id-mapping table is required on top of the cause crosswalk. Requires
  registration and a token.

Confirm both against live responses before writing the loader. Given the 500s I saw, build the
loader so a failed refresh leaves the last good rows in place and records the failure in
`data_quality_issue`, exactly as the ingestion pipeline already does for registries.

## 4. UI placement

The panel sits under `SiteMap` inside the existing `.si-results` grid column, as a sibling card.
It should render from `response.prevalencePanel` — carried on the same response as the sites, so
one request still produces one reproducible run — and must show, per country in the request:
the estimate, its uncertainty interval, the source and release, the year, and an explicit
"no mapped cause for this indication" state, which will be the honest answer for descriptors such
as D060825 Cognitive Dysfunction.

No component code is included here: §1–§3 are a go/no-go assessment, and the mapping and licensing
decisions change the contract the component would consume.

## 5. Recommended sequence

1. Clear the IHME commercial licence and the ICD-11 ND constraint. If IHME is not cleared, WHO GHO
   alone is a much thinner panel — scope the feature accordingly rather than building for both.
2. Verify both APIs against live responses, from a host that can reach them.
3. Build `mesh_cause_map` for your top ~60 indications by trial volume, with a review queue.
4. Migration 0008 + a scheduled loader with last-known-good semantics.
5. Aggregation rollup + contract + panel.

Steps 1 and 3 are the schedule risk. The HTTP client and the React card are the easy parts.

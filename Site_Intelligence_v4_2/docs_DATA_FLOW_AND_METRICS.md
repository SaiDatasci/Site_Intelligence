# System Data Flow & Metric Definitions — engine 0.10.0 (post-v4)

Every definition below is read off the code in this tree. Where a metric's behaviour changed in
v4, the previous behaviour is stated so an existing run can be reinterpreted rather than silently
compared.

---

## 1. Layer map

Dependency direction flows downward only; the import boundary is enforced by
`tests/site_intelligence/test_delivery.py::test_package_never_imports_legacy_api`.

```
acquisition/     network + file access (ClinicalTrials.gov, CTIS)
registries/      per-registry extractors and vocabularies
normalization/   SourceRecord → TrialRecord; MeSH terminology; site name keys; placeholders
storage/         SQLite store, migrations, repository interface
linkage/         site entity resolution (union-find over per-city blocked pairs)
ingestion/       pipeline orchestrating all of the above
aggregation/     canonical trials → site and city rollups
delivery/        API contracts, links, serialisers
scoring/         criteria C1–C5 → SMAA-2 ranking
api/             FastAPI HTTP layer
```

---

## 2. Write path (ingestion)

```
registry payload
   │  acquisition + registries/<r>.extract()
   ▼
SourceRecord ──► normalization.normalize_record() ──► TrialRecord
   │                 ├─ dates.parse_partial_date        → PartialDate{value, precision}
   │                 ├─ terminology.MeshMatcher          → mesh_ui, tree_numbers, match_tier
   │                 ├─ placeholders.detect_placeholder   → LocationClass, MaskingReason
   │                 ├─ site_names.site_name_key          → per-city name key
   │                 └─ termination.classify_termination  → TerminationCategory
   ▼
repo.store_raw()            → raw_record          (payload hash, immutable)
repo.upsert_trials(batch)   → trial, trial_secondary_id, trial_sponsor,
                              trial_condition, trial_location, country_status,
                              trial_missing_field, area_trial
   ▼
pipeline._resolve_sites()   → repo.prune_orphan_sites() + linkage.resolve_and_store()
                              writes site, trial_location.site_id, site_merge_candidate
pipeline._link(run_id)      → repo.assign_canonical_ids()  → trial.canonical_trial_id
   ▼
repo.finish_run()           → ingestion_run (+ watermark_after only for `updates`)
```

Both post-steps run even when acquisition raises, so a partial run never leaves unresolved sites.

### Tables (migration 0001 + 0002–0006)

| Table | Grain | Notes |
|---|---|---|
| `raw_record` | one registry payload | `raw_payload_hash` for change detection |
| `trial` | one **registration** | `canonical_trial_id` groups registrations of one trial; `content_hash` excludes `retrieved_at`; **v4 adds** `start_date_type`, `primary_completion_date_type`, `completion_date_type` |
| `trial_secondary_id` | (trial, id_type, value) | NCT · EU_CT · EUDRACT · SPONSOR_PROTOCOL — the crosswalk keys |
| `trial_sponsor` | (trial, ordinal) | `is_lead`, `sponsor_class`, `class_source` |
| `trial_condition` | (trial, ordinal) | `mesh_ui`, `tree_numbers` (JSON), `match_tier` |
| `site` | canonical site | display name, city_key, country |
| `trial_location` | one registry location row | `location_class`, `masking_reason`, `site_id` (NULL when masked), `sponsor_label_mismatch` |
| `country_status` | (trial, country) | CTIS per-country status, end reason, termination category |
| `area_trial` | (city_key, trial) | city-level presence incl. masked locations |
| `trial_missing_field` | (trial, field) | `MissingReason` — a missing value is a state, never a zero |
| `ingestion_run` | one run | watermark before/after, counts, status |
| `data_quality_issue` | one issue | linked to a run |
| `site_merge_decision` | (city, name_key_a, name_key_b) | human APPROVE/REJECT, stored by name |

---

## 3. Read path (a recommendation request)

```
POST /v1/recommendations
   │  api/routes/recommendations.py
   ▼
services.recommend()
   ├─ data_version = repo.data_version()
   ├─ resolved_window = request.time_window?.to_domain() ?? TimeWindow()      ← v4
   └─ run_id = cache_key("run", {request, resolvedAnchorDate, limit}, data_version)
         │ LRU HIT → return cached (X-Cache: HIT)
         ▼ MISS, under a BoundedSemaphore(max_concurrent_runs)
      services._compute()
         ▼
      scoring.ranker.rank_sites(repo, RankRequest)
         ├─ aggregation.service.Aggregator.build()
         │     ├─ repo.aggregation_inputs(countries)
         │     ├─ aggregation.facts.build_canonical_trials()   registrations → CanonicalTrial
         │     ├─ aggregation.rollups.build_site_rollups()      → SiteRollup  (named sites only)
         │     └─ aggregation.rollups.build_city_rollups()      → CityRollup  (incl. masked rows)
         ├─ pool = [s for s in sites if _eligible(s, request)]   sorted by site_id (determinism)
         ├─ scoring.criteria.build_criteria(pool, cities)        → CriteriaMatrix
         ├─ scoring.criteria.completion_table(matrix, seed+1)    → Beta posterior quantiles
         └─ scoring.smaa.run_smaa(matrix.normalised, samplers={C3}, …)
         ▼
      scoring.contracts.to_site_result()  → delivery.contracts.SiteResult
```

### Canonical-trial merge rules (`aggregation/facts.py`)

* **status** (recruiting / lifecycle / end reason / termination category) comes from the
  registration updated most recently (`_freshest`), so a stale record cannot override a fresh one;
  ties break on the more active status then `trial_uid`.
* **start date** = earliest across registrations; **completion dates** = latest known.
* **phases, MeSH UIs, tree numbers** (incl. CTIS therapeutic-area branches) = union.
* **lead sponsor** from the status-source registration, falling back to any.

### Time weighting (`models/time_window.py`)

Every historical aggregate is `Σ w(t)·f(t)`. Nothing in storage depends on the window, so changing
it needs no rebuild.

| Mode | w(t) | Default |
|---|---|---|
| `HARD` | 1 inside `[anchor − length_years, anchor]`, else 0 | **yes**, `length_years = 5` |
| `DECAY` | `2^(−age_years / half_life_years)`, 0 before the horizon | — |
| `NONE` | 1 for everything up to the anchor | — |

Rules that matter: an event dated **after** `anchor_date` always gets weight 0 (this is what makes
back-testing leakage-free, and it already excluded future-dated starts before v4); YEAR-precision
dates count in HARD only if the whole year falls inside the window, and are evaluated at mid-year in
DECAY; undated events get 0 unless `UndatedPolicy.ALL_TIME_ONLY` and mode is `NONE`.
**"Recruiting now" is a snapshot at `anchor_date` and is never weighted.**

### Initiation gate (`aggregation/initiation.py`, new in v4)

A date is not an initiation event. `initiation_verdict(trial, as_of)` tests **status first**:

| Condition | Counts as experience |
|---|---|
| `lifecycle == PLANNED` | no — "not opened" |
| `end_reason == WITHDRAWN` | no — "never enrolled" (**this is an `EndReason`, not a `Lifecycle`**) |
| no start date | no |
| `start.period_start > as_of` | no |
| `start_date_type == ESTIMATED` and lifecycle not in {ONGOING, HALTED, ENDED} | no — uncorrected estimate |
| lifecycle not in {ONGOING, HALTED, ENDED} | no — unconfirmed (incl. `UNKNOWN`) |
| otherwise | **yes** |

Measured in this repository's database: **213 trials** (153 `PLANNED` + 60 `WITHDRAWN`) carry past
start dates and were previously counted as site experience; a date-only filter would have caught 6.

`recruiting_is_verifiable(trial, as_of, months=18)` is the symmetric rule for C4/C5: a recruiting
claim whose primary completion date has passed, or that has not been updated in 18 months, is not
evidence of current activity.

---

## 4. Metric definitions

### 4.1 Criteria matrix (`scoring/criteria.py`)

`CriteriaMatrix.raw` holds the natural units; `.normalised` is what SMAA consumes, all in [0, 1]
with higher = better. C1 is present only when the request carries an indication.

| Id | Label | Raw quantity | Direction | Normalisation |
|---|---|---|---|---|
| **C1** | alignment | `SiteRollup.aligned_volume` — Σ w(t) over distinct canonical trials matching the indication | higher | mid-rank percentile |
| **C2** | volume | `SiteRollup.volume` — Σ w(t) over all distinct canonical trials | higher | mid-rank percentile |
| **C3** | completion | Beta posterior mean `(α₀+Σw·done)/(α₀+β₀+Σw·done+Σw·attributable_term)` | higher | **none — used as the rate itself** |
| **C4** | competition | `max(0, city.competing_now − site.aligned_recruiting_now)`; without an indication, `city.recruiting_now − site.recruiting_now` | lower | `1 − percentile` |
| **C5** | load | `SiteRollup.recruiting_now` — trials recruiting at the site now (unweighted snapshot) | lower | `1 − percentile` |

`percentile(x) = (count_below + 0.5·count_equal) / n` — mid-rank, so ties share a value and no
arbitrary cap such as "50 trials = maximum" is needed.

`NormalisationMode.LOG_MINMAX` (`log1p` then min–max) exists and preserves the cardinal spacing that
rank transforms discard, but it is **not the default and `ranker.rank_sites` passes no mode**, so it
is unreachable without a code change. Enabling it changes recommendations and needs a point-in-time
backtest first.

**Effective ranges.** `CriteriaMatrix.effective_ranges` reports each column's attained span. With
heavy ties a mid-rank percentile cannot reach 1.0, so a uniform Dirichlet is *not* a uniform prior
over criterion influence. Measured on a 3,069-site pool: C4 max 0.955, C5 max 0.860 against 1.000
for C1/C2; C3 as a rate spans 0.252. A note is emitted whenever a span is under 0.9.

**Known redundancy, not fixed.** On that same pool, Spearman(C2, C5) = **0.86** and
Spearman(C1, C2) = 0.65 — volume and load are one latent "site size" factor entered twice with
opposite sign, so w₂ and w₅ partially cancel across the simplex. C3 is the only near-orthogonal
criterion (|ρ| ≤ 0.10). Orthogonalising {C1, C2, C5} would change what the engine recommends and was
deliberately left out of v4.

### 4.2 C3 in detail — the completion record

**Prior** (`fit_beta_prior`): Beta-Binomial **marginal likelihood**, fitted on **integer**
ended-trial counts from `ended_counts(sites)` — `SiteRollup.completed_n` /
`attributable_terminations_n`, or derived from `TrialEvidence` where `weight > 0` if the rollup
patch is not yet deployed. The mean is fixed at the pooled rate and the strength is optimised in
one dimension over `[0.5, 200]`. `BetaPrior.clamped` is set when the optimum sits at a limit, and
the strength is then reported exactly at that limit. `fit_beta_prior` **raises** if handed
non-integer counts.

> *Why integers.* The previous method-of-moments estimator removed binomial sampling variance with
> `pooled·(1−pooled)/totals`, valid only for integer counts. Under `TimeWindowMode.HARD` weights are
> exactly 1.0 or 0.0 so it was correct; under `DECAY` the fractional weights inflated the estimate,
> drove `between ≤ 0`, and silently clamped strength to 200 — collapsing C3 to a 0.030-wide band.
> Measured: HARD → Beta(14.36, 2.81) strength 17.2; DECAY → Beta(172.99, 27.01) strength 200.0.
> The MLE recovers strength 9.67 against a true 10 on simulated heterogeneous data.

**Posterior**: the prior plus the **window-weighted** evidence (recency discounting is intended
here). **Attribution**: only `TerminationCategory.RECRUITMENT` counts against a site
(`rollups.ATTRIBUTABLE_TERMINATIONS`). `COMPLETED` counts for it. `WITHDRAWN` is reported and never
counted. Safety, efficacy, business/funding, `OTHER` and `NOT_STATED` are reported as
non-attributable.

> Across CT.gov industry interventional trials with 2021+ start dates, this moves charged
> terminations from **826 to 331 (−60%)**: the old `OTHER` bucket held 480, of which 204 named a
> sponsor or programme cause the `BUSINESS_OR_FUNDING` pattern missed. A reason that is *present but
> unrecognised* stays `OTHER`; only absent text is `NOT_STATED`; neither is attributable.
>
> **Residual misspecification.** A recruitment termination is a *trial-level* event shared by every
> site on the trial. Charging it in full to each participating site over-penalises sites that
> recruited well on a trial that failed elsewhere. The rigorous treatment is a hierarchical logistic
> model with a trial-level random effect; that is a model layer, not a classifier fix.

**Uncertainty**: `completion_table` builds 128 exact `beta.ppf` quantiles per site (numpy order
statistics over 4,096 draws when scipy is absent). `completion_sampler` draws a random quantile per
site per SMAA draw. **No pool percentile is applied.**

> Previously the sampled rates were ranked against the pool's **posterior means**. Means are shrunk
> and narrow while draws are wide, so draws fell outside the reference range and the percentile
> pinned to 0 or 1: **55.0% of C3 draws landed at the rails** under the default HARD window (94.6%
> under DECAY), making C3 a near-Bernoulli noise source. After the fix: **0.0%**.

### 4.3 SMAA-2 outputs (`scoring/smaa.py`)

Additive utility `u_i(w, ξ) = Σⱼ wⱼ · x_ij(ξ)` over the enabled criteria. Weights are uniform on the
simplex, `Dirichlet(1,…,1)`, optionally restricted to `w_i ≥ w_j` by rejection sampling
(`--prefer alignment>volume`). Defaults: 10,000 draws, chunk 500, seed 20261026.

Ranks come from **one argsort per chunk**: `_tie_blocks` returns `g` (strictly better count) and `t`
(tie-block size) per draw and alternative.

| Field | Definition |
|---|---|
| `rank_acceptability[i, r]` | share of draws at rank `r`, fractional credit `clip(min(r, g+t) − max(r−1, g), 0, ∞)/t` |
| `top_k_acceptability[i]` | `Σ_{r≤K} b_i^r`, equivalently mean of `clip(K−g, 0, t)/t` — **the primary sort key** |
| `expected_rank[i]` | mean **mid-rank** `g + (t+1)/2` |
| `expected_rank_se[i]` | `sd(rank)/√N` — new in v4 |
| `first_rank[i]` | `b_i^1`, with ties shared |
| `central_weights[i]` | mean weights **conditional on top-K membership**, credit-weighted; NaN if never in the top K |
| `central_weights_first[i]` | the legacy rank-1 conditioning, retained for continuity |
| `confidence_factor[i]` | share of criteria draws in which `i` ranks first under its own central weights; shortlist only; ties shared |
| `acceptance_rate` | weight-constraint acceptance under rejection sampling |
| `precision` | `1/(2√N)` = 0.005 at N = 10,000 |

Three corrections behind that table:

1. **Tie handling.** Ranks were assigned by `argsort` index order. Five identical alternatives at
   K = 2 returned `[1.0, 1.0, 0, 0, 0]` and ranks 1–5; they now each return 0.400 and mid-rank 3.0.
   With the C3 sampler active the divergence on a real pool was ≤ 0.001 — the defect was severe only
   in the degenerate no-sampler case the grid was exposing.
2. **Central weights.** Conditioning on rank 1 made the field NaN for **95.4%** of a 3,069-site pool
   (only 4.59% of alternatives ever rank first), including most sites with non-zero top-K
   acceptability. Top-K conditioning raises non-null coverage to **29.00%**.
3. **`precision` is a Monte-Carlo bound on an *acceptability*, not on `expected_rank`.** The expected
   rank's standard error is `sd(rank)/√N`, which on a degenerate pool (rank sd ≈ 700) is about 7 rank
   positions. Use `expected_rank_se`; do not print decimals the simulation cannot support.

### 4.4 Candidate pool and eligibility (`scoring/ranker.py`)

Hard constraints: **named canonical sites** (masked locations are never candidates) in the requested
countries with at least `min_aligned` indication trials in the window, or any trial in the window
when no indication is given.

**The pool is built across all requested countries at once** — `build_criteria` percentiles over the
whole set, so there is no per-country normalisation. Measured effect of pooling (breast-cancer pools,
3,346 US and 430 ES sites): C2 percentile shifts by a mean of +3.1 points, max 6.1, and **no site
moves more than 10 points**; ES sites are if anything slightly over-represented in the pooled top
decile (16% against an 11% share of the pool). What *does* break across borders is `K`: top-10 of
430 is the top 2.33%, top-10 of 3,776 is the top 0.26%, so `topKAcceptability` is not comparable
across requests.

### 4.5 Grid counters (`delivery/contracts.SiteResult`, new in v4)

Both are **distinct canonical trials inside the request's time window**, counted from
`SiteRollup.evidence` where `TrialEvidence.weight > 0` — not derived from the normalised criteria:

| Field | Meaning |
|---|---|
| `indicationTrials` | trials for the requested indication at this site (`RankedSite.aligned_trials`) |
| `generalVolume` | trials across all indications at this site |

Invariant enforced by the model: `indication_trials ≤ general_volume`, and
`evidence_total ≥ len(evidence)`. `criteria[]` is unchanged and still returned in full for audit;
the UI simply no longer renders it.

`ConfidenceLevel` (display only, `ranker._confidence`): `HIGH` when evidence trials ≥ 5 **and** ended
trials ≥ 3; `MEDIUM` when evidence ≥ 2 **or** ended ≥ 1; else `LOW`.

### 4.6 City rollups and masking

`CityRollup` counts distinct canonical trials in a city and tracks `named_site_count` and
`masked_location_count` separately. **Masked locations do feed city competition (C4)** — 2,576 of
20,295 location rows in this database are `MASKED` — so C4 is not biased by excluding masked rows
from the candidate pool.

> **Open, not patched: C5 is.** A site that also appears under a sponsor placeholder
> ("Novartis Investigative Site") contributes to city competition but not to its own load, so it
> looks less loaded than it is. Masking concentrates among the largest sponsors, so the bias favours
> big-pharma-partnered sites. The fix is a modelling choice — city-level imputation or a per-site
> coverage flag — not a bug fix.

---

## 5. Cache and versioning

```python
cache_key(kind, payload, data_version)
    = f"{kind}_{sha256(f'{kind}|{ENGINE_VERSION}|{data_version}|{canonical_json(payload)}')[:20]}"
```

`payload` for a recommendation is `{request, resolvedAnchorDate, limit}` — the **resolved** anchor
date is included as of v4, because `request.time_window` serialises as `null` when the caller omits
it while `_compute` resolves it to `TimeWindow()` with `anchor_date = today`. Without it, a run
cached today was served tomorrow under yesterday's anchor.

`data_version` = `sha256(f"{run_count}|{max_finished_at}|{decision_count}|{max_decided_at}|{schema_version}")[:16]`
— so a completed ingestion, a site-merge decision, or a migration all invalidate every cached run.
`ENGINE_VERSION` is a manual string: **a scoring change shipped without bumping it will be served
from cache.**

---

## 6. Change summary for interpreting historical runs

| Behaviour | Before | Engine 0.10.0 |
|---|---|---|
| C3 draws at the percentile rails | 55.0% (HARD) / 94.6% (DECAY) | **0.0%** |
| Non-null `centralWeights` | 4.59% (conditional on rank 1) | **29.00%** (conditional on top-K) |
| Expected rank of the top-ranked site | 336.5 | **132.9** |
| C3 point-value span | 0.305 | 0.252 |
| Completion prior strength (HARD) | 17.2 | 29.1 (identified either way) |
| Spearman(top-K acceptability, evidence) | 0.31 | 0.29 — **does not improve** |
| Top-10 shortlist overlap | — | 9 of 10 unchanged |
| Terminations charged to sites | 826 | **331** |
| Never-initiated trials counted as experience (this DB) | 213 | **0** |

The shortlist barely moves. That is the correct result: as shipped, C3 was nearly constant in its
point values, so it contributed almost no ordering signal — only noise. The v4 fixes repair the
expected-rank column, the central weights, the confidence factor and the evidence accounting. They
do **not** stop the engine shortlisting sites with ~1 ended trial; making evidence a precondition is
a hard constraint in `ranker._eligible`, a product decision rather than a scoring change.

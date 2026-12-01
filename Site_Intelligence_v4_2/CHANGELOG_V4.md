# v4 engine corrections + operations grid + evidence tab + epidemiology + global-burden ingestion + UI refactor

> **v4.5 — the blank choropleth: a default-parameter shadowing bug.**
>
> `PrevalencePanel` declared its own `centroids = {}` default and passed it down
> explicitly: `<PrevalenceMap centroids={centroids} …>`. A JavaScript default parameter
> fires only on `undefined`, so the empty object **beat** `PrevalenceMap`'s bundled
> `COUNTRY_CENTROIDS` default. Every `centroids[iso]` lookup missed, every marker hit
> `if (!at) return null`, and the map drew base tiles plus a legend with nothing on them —
> while the sidebar, the BROADER warning and the licence badge all rendered correctly,
> because those read the API response directly and never touch the centroid table.
>
> Neither of the two hypothesised causes was involved:
> *Missing coordinates in `who_ghe.csv`* — that file is not supposed to carry coordinates.
> Countries are ISO alpha-2 and the geometry comes from the 250-entry bundled table.
> *A headcount metric blocking `prevalence_pct`* — the demo metric is `RATE_PER_100K`, not
> `NUMBER`, and `read_who_ghe` derives `prevalence_pct = value / 1000`, giving ES 1.18% and
> US 1.34%. The `NUMBER` guard never fired; the sidebar printing "1,340/100k" is the proof.
>
> The panel's default is removed, so the prop stays `undefined` and the map's own default
> applies. Marker geometry moved to a pure `markersFor()` in `scale.ts`, which is DOM-free
> and therefore testable — four new assertions in `prevalence-check`, one of which pins the
> exact failure (`markersFor(rows, {}, breaks).length === 0`). Suite: **21/21**.
>
> **Verified against the corpus, not asserted.** Diabetes Mellitus (D003920) has **zero**
> German location rows, while Germany holds **542** location rows overall — so "No site
> meets the criteria" is a data-scope result, not a routing or MeSH-matching failure.
> D003920 reaches 10 countries: US 40 sites / 11 trials, RU 38 / 1, CA 11 / 2, ES 2 / 2,
> then single sites in NL, IL, GB, FR. A live ranking reproduces the UI exactly: D003920 +
> US → **31 sites**.


> **v4.4 — map diagnosis, twin-map restack, evidence row format.**
>
> **The map is not broken. There is nothing to draw.** All three hypothesised causes were
> checked and none holds:
> *Missing Leaflet CSS* — `leaflet/dist/leaflet.css` is imported in `SiteMap.tsx:2`, and the
> site map renders correctly in the same screenshot, which proves the stylesheet is loaded.
> *0px height collapse* — `PrevalenceMap` sets an inline `height` (default 320) on its
> container; `.si-prev-map` never resolves to 0.
> *Markers failing to bind* — there are no markers to bind. `mesh_cause_map` ships empty, so
> `GET /v1/epidemiology/{ui}` returns `blocks: []` and the panel renders the unmapped note
> instead of a map. That is the same safety gate reported last round as "functioning
> perfectly"; it is also the reason no map has ever appeared.
>
> The *"Choose an indication above"* text in the screenshot is likewise correct behaviour,
> not a bug: it is the mid-typing state from the screenshot above it, where "diabete" has
> been typed and no concept selected yet, so `concept` is null.
>
> **The silent mock fallback was not implemented, and should not be.** A hardcoded
> DE 5.2% / ES 4.8% / US 6.1% that activates whenever data is "empty or unmapped" would fire
> in *every* production session, because empty is the normal state until the crosswalk is
> reviewed — rendering invented epidemiology beside a site shortlist and defeating the gate
> above. Two safe replacements ship instead:
> 1. `data/samples/prevalence_demo/` loads through the normal path in four commands and gives
>    a real map on a scratch database (figures signed `DEMO_NOT_REVIEWED`). Documented in
>    `README_FRONTEND.md`; verified to return ES/FR/US with bounds and licence.
> 2. A `devSample` prop on `PrevalenceMap` — opt-in, ignored outside `import.meta.env.DEV`,
>    never triggered by empty data, and watermarked with a red SAMPLE DATA banner.
>
> **Two genuine fixes, one of which you half-intuited.** `leaflet.css` is now imported by
> `PrevalenceMap` as well: relying on an unrelated component's side effect means the map
> renders unstyled the moment `SiteMap` is lazy-loaded or moved. The container is now
> explicit (`height`/`width`/`display`), since Leaflet measures on mount.
>
> **Twin-map restack.** The panel moved out of its full-width row into a `.si-mapstack`
> column in the results grid, directly under the site map, matched widths and radii.
>
> **Evidence rows** now read `<enrolled> enrolled ➔ <completed> completed`; start date is
> gone. This needed a backend change — `TrialRef` had no enrolment field — so
> `enrolledCount` and `enrolledType` were added to the contract and the client regenerated.
>
> `enrolledType` matters and is rendered: **1,187 of 2,564 trials (46.3%) carry a PLANNED
> target rather than actual accrual**, and all of them have no posted results. Printing
> "650 enrolled" for a protocol target overstates throughput at precisely the sites still
> recruiting, so PLANNED renders as "650 planned ➔ no results posted". Only **403 trials
> (15.7%)** have both numbers; **18** post a completed count of 0, which stays visibly
> distinct from null.


> **v4.3 — global-burden ingestion, source seeding, working map fallback.**
>
> **Two runtime claims from the 0.10.0 verification need correcting.**
>
> *"Searching D003920 confirms the top-level category prefix bug is resolved."* It does not
> test it. `resolve_indication()` expands a MeSH UI to that descriptor's **own dotted tree
> numbers** (D003920 → C18.452.394.750, C19.246) and never emits a bare category letter, so
> the category branch of the matcher is not reached by any UI search. What that query
> confirms is descendant matching, which already worked before the fix (C19 → 45 trials,
> measured pre-fix). The category fix is exercised by `--tree C` on the CLI.
>
> *"The `ResultsGrid` lexicographic sorting logic."* The grid does not sort lexicographically
> and is not user-sortable. It sorts numerically and fixed:
> `topKAcceptability` descending, then `expectedRank` ascending. That is deliberate — the
> engine review called out that re-sorting by expected rank alone produces a contradictory
> reading, because the two statistics describe different features of the same distribution.
> Had it been lexicographic, rank 9 would have sorted above rank 31.
>
> **A second instance of the prefix bug, in the opposite direction.**
> `MeshIndex.in_any_prefix` used a bare `str.startswith`, which crosses sibling boundaries:
> `"C04.588.614".startswith("C04.58")` is True although C04.58 is not an ancestor, and
> `"C10.228".startswith("C1")` is True although C1 is not a category. It is live in the
> matcher's disease/non-disease classification. Both call sites now share one rule,
> `models/mesh_tree.tree_number_matches`.
>
> **The circle-marker fallback was wired but inert.** `PrevalenceMap` accepted a `centroids`
> prop defaulting to `{}`, and nothing passed one, so with no boundary GeoJSON the map
> rendered empty. `prevalence/centroids.ts` now bundles 250 representative points — a few KB
> against 250 KB–2 MB of polygons, and no licensing question — and is the prop default.
> Marker radius and opacity now scale against the **largest observed value in the block**
> rather than a constant: prevalences span four orders of magnitude across indications, and
> a fixed scale makes a rare disease invisible. Radius goes as √value so marker *area* is
> proportional.
>
> **`scripts/ingest_global_burden.py`** scales the corpus past its neurology skew. Branch
> selection is driven by the local MeSH index, not CT.gov's browse branches: measured,
> `AREA[ConditionBrowseBranchAbbrev]BC04` returns **0** studies while
> `AREA[ConditionMeshId]D003920` returns **8,224**. Verified live — `--plan-only` reports
> C18 → 354 descriptors / ~3,808 hits and C19 → 171 / ~2,267; a bounded run ingested 40
> endocrine trials into 72 resolved sites.
>
> **`epi seed-sources`** registers WHO_GHE, IHME_GBD and EUROSTAT with their licence strings
> (idempotent, each overridable). The WHO row is corrected here: **CC BY-NC-SA 3.0 IGO**, not
> the CC BY-4.0 placeholder carried in v4.2.


> **v4.2 — universal indications + Epidemiology & Prevalence Module.**
>
> **The "remove Alzheimer's hardcoding" premise was false.** All 15 grep hits for Alzheimer's
> across `ingestion/`, `aggregation/` and `normalization/` are CLI docstring examples
> (`--mesh D000544`) and a site-name speciality word list that already contains oncology,
> cancer and cardiology terms. No descriptor, tree branch or cause is pinned anywhere in the
> matching path, and tree traversal already worked for every branch tested: **C04 → 72
> matching trials, C14 → 170, C10 → 2,485, C16 → 67, C19 → 45**.
>
> One **genuine** bug was found and fixed. A top-level category prefix matched **nothing**,
> because `tree.startswith(prefix + ".")` builds `"C."` and no tree number is written that way
> — the category letter is glued to the first level (`C10.228.140`). Every narrower prefix
> worked, so the defect was invisible until a whole category was requested. Measured after the
> fix: **C 0 → 2,494 trials, F 0 → 2,505**; narrower prefixes unchanged. The matcher is now
> `tree_number_matches()` in `aggregation/facts.py`, case- and whitespace-normalised because
> prefixes are user input on both the CLI and the API, and pinned by 17 cases in
> `test_tree_matching.py`.
>
> **The real constraint on universal disease support is data scope, not code.** This database
> holds **2,564 trials, ~97% neurology**, against **35,582 industry interventional CT.gov
> studies with 2021+ start dates** (573,277 location rows, 145 countries). Scaling is an
> ingestion exercise. The measured compute ceiling: n=3,069 sites → 9.0 s / 188 MB;
> n=30,000 → 101.9 s / 1.8 GB; n=100,000 → ~407 s / 6.1 GB at 10,000 draws.
>
> **Epidemiology module.** Migration **0008** adds `prevalence_source`, `mesh_cause_map` and
> `prevalence_estimate` (schema_version 7 → **8**); `epidemiology/` adds models, three file
> readers, a loader, a query layer and an `epi` CLI group; `GET /v1/epidemiology/{mesh_ui}`
> returns one block per source. `src/components/prevalence/` adds a Leaflet choropleth twin
> map beneath the site map, a per-country table and a source toggle.
>
> Three deliberate deviations from the requested DDL, and the reasoning, are in
> **Deviations from the requested schema** below. The crosswalk **ships empty** —
> see **Why `mesh_cause_map` is empty**.


> **v4.1 — evidence tab.** `TrialRef` gains `recruitmentStatus`, `completedParticipantsCount`
> and `completedPeriodCount`; migration **0007** denormalises the two counts onto `trial`.
> Extracted from `resultsSection.participantFlowModule`, which is already present in **403 of
> 2,551** stored CT.gov payloads — `ingest reprocess` populates them with no network. Suite is
> now **464 passed** (447 + 17 new in `test_evidence_fields.py`).
>
> `recruitmentStatus` has **six** states, not the two requested: a binary Completed/Ongoing field
> would mislabel **646 of 2,564 trials (25.2%)** in this database (187 PLANNED, 245 UNKNOWN,
> 147 TERMINATED_EARLY, 60 WITHDRAWN, 7 HALTED). `RecruitmentStatus.is_ongoing` gives the binary
> reading where one is genuinely needed.
>
> `completedParticipantsCount` is the **first** posted results period, not the last: in
> NCT01224106 the double-blind phase had 552 completers and the open-label extension only 104,
> because just 154 of the 552 entered it. `completedPeriodCount > 1` flags the partial case and
> the UI footnotes it. A posted **0 is preserved and kept distinct from null** — 18 trials post
> `COMPLETED: 0` (17 terminated, one ongoing interim).

Applied to this tree and verified in it. `ENGINE_VERSION` 0.9.1 → **0.10.0** (it is part of the
cache key, so the bump invalidates every pre-fix cached run).

## Deviations from the requested schema (migration 0008)

The three tables were requested with a specific shape. Each deviation below exists because the
requested shape cannot hold the data the three sources actually publish.

**1. `mesh_cause_map` is keyed `(mesh_ui, source_id)`, not `(mesh_ui)`.**
WHO GHE, IHME GBD and Eurostat use *disjoint* cause vocabularies — GHE cause codes, GBD integer
`cause_id`s and Eurostat ICD-10 groupings. A single-column key forces one mapping to stand for
all three sources, which is only correct if they partition disease identically. They do not. The
key also carries `match_tier`, mandatory, because most mappings are BROADER or NARROWER rather
than EXACT, and a panel that hides that asserts a precision the crosswalk does not have.

**2. `prevalence_estimate` keys on `(source_id, mesh_ui, country_iso, year, sex, age_group, metric)`.**
The requested key holds exactly one vintage and one stratum per country. Every source publishes
multiple years, both sexes plus a combined figure, and several age bands. With the narrow key a
re-load of a new vintage silently overwrites the old one and no trend is recoverable; worse, two
strata of the same country-year collide and the last writer wins. The query layer returns the
latest year per country unless an explicit `year` is requested.

**3. `prevalence_pct` is accompanied by `metric` and `value`, not replaced by them.**
GBD's native metric is rate per 100,000 and it also publishes absolute counts. Storing only a
percent would require a lossy conversion on ingest and would make an absolute headcount
unrepresentable. `value` + `metric` is what the publisher said; `prevalence_pct` is the derived
convenience column the choropleth reads and is **null** when the metric is a headcount. The map
refuses to shade a NUMBER-metric source rather than shade a population count as a density.

## Why `mesh_cause_map` ships empty

It would have been easy to seed a starter crosswalk for the top indications. It is not safe.
A guessed mapping is indistinguishable downstream from a reviewed one: both render as an
authoritative prevalence figure next to a site shortlist, and the figure drives enrolment-rate
assumptions. The crosswalk is an epidemiological judgement — 756 distinct MeSH descriptors are
in use in this corpus against roughly 370 GBD causes, and common indications such as **D060825
Cognitive Dysfunction (703 trials here)** have no epidemiological cause at all.

So the table ships empty with a review workflow, and the worklist is generated from *your* data
rather than invented:

```
python main.py epi worklist --out crosswalk.csv --top 60
# → 60 descriptors ranked by trial count, cause_code/match_tier/decided_by blank
# → an epidemiologist fills and signs the rows
python main.py epi load-map --file crosswalk.csv        # rows with no cause_code are skipped
```

`load-map` refuses any row without both `cause_code` and `match_tier`, so an unreviewed line
cannot enter the table by accident. An unmapped descriptor is a **first-class answer**: the API
returns 200 with an empty `blocks` array and the note *"…it is not zero"*, and the panel renders
that sentence instead of a zero-shaded map. A 404 would invite a retry loop; a zero would be a
false negative in a feasibility decision.

## Licence posture (recorded per source, enforced at the UI)

`prevalence_source.licence` is a required column and is surfaced in a footnote badge on every
panel, because the licences differ and one of them gates commercial deployment:

| Source | Licence as recorded | Consequence |
|---|---|---|
| WHO GHE | CC BY-NC-SA 3.0 IGO (WHO standard data terms) | share-alike; **verify per release** |
| IHME GBD | free-of-charge **non-commercial only** | **needs commercial clearance before a pharma/CRO deployment** |
| Eurostat | CC BY 4.0 (reuse policy) | usable; attribution rendered |
| WHO ICD-11 | CC BY-ND | derivative crosswalks may not be redistributed |

Country polygons are **not** bundled. A world-boundary GeoJSON is 250 KB–2 MB and is its own
licensing decision (Natural Earth is public domain, GADM is not redistributable commercially).
`PrevalenceMap` therefore falls back to circle markers when no `boundaries` prop is supplied,
so the module is useful before that decision is made.

## Verified in this repository

```
backend   447 passed            pytest tests/            (all green)
frontend  tsc --noEmit          clean
frontend  SSR render-check      15/15 PASS against a live API on this repo's own database
database  migration 0006        applied, schema_version 5 → 6
```

`scripts/render-check.tsx` is new and is the evidence for the UI claims: it starts from a real
`POST /v1/recommendations` response and asserts the grid renders the counters, does **not**
render the criterion columns, and is ordered by P(top K) descending.

## Backend — engine corrections

| | Change | File |
|---|---|---|
| F5 | C3 no longer re-percentiled against the pool's posterior means. The completion rate is already a probability in [0, 1] and is used as the criterion value directly; the SMAA sampler draws exact `beta.ppf` quantiles of the same posterior. Measured on a 3,069-site pool: draws at the percentile rails **55.0% → 0.0%**. | `scoring/criteria.py` |
| F2 | `central_weights` conditioned on top-K membership instead of rank 1. Non-null coverage **4.59% → 29.00%**; `central_weights_first` keeps the old definition. | `scoring/smaa.py` |
| F1 | Tie-aware mid-ranks and exact top-K credit `clip(K-g,0,t)/t` from one argsort. Five identical alternatives at K=2 now each get 0.400 instead of 1.0/1.0/0/0/0. | `scoring/smaa.py` |
| F4 | Beta prior fitted by Beta-Binomial marginal likelihood on **integer** ended-trial counts (latent bug: the method-of-moments variance correction is only valid for integers, and `TimeWindowMode.DECAY` feeds it fractional weights, which silently clamped prior strength to its 200 ceiling). Recovers strength 9.7 against a true 10; clamping is now surfaced on `BetaPrior.clamped`. | `scoring/criteria.py` |
| F6 | `CriteriaMatrix.effective_ranges` reports each column's attained span, so the API can say that a uniform Dirichlet is not a uniform prior over influence. | `scoring/criteria.py` |
| F7 | Only `RECRUITMENT` terminations are charged to a site. Across CT.gov industry interventional trials (2021+), charged terminations fall **826 → 331 (−60%)**; 204 of the 480 in the old `OTHER` bucket named a sponsor or programme cause. | `normalization/termination.py`, `aggregation/rollups.py` |
| Leak | New `aggregation/initiation.py`: status first, date second. `Lifecycle.PLANNED` and `EndReason.WITHDRAWN` never count as experience. **In this database: 213 trials (153 planned + 60 withdrawn) carry past start dates and were being counted; a date-only filter would have caught 6.** | `aggregation/initiation.py`, migration `0006` |
| Cache | The time window is resolved **before** the cache key is built. `request.time_window` serialises as null when omitted while `_compute` resolves it to `TimeWindow()` with `anchor_date = today`, so a run cached today was served tomorrow under yesterday's anchor. | `api/services.py` |
| Schema | `0006_initiation_flags.sql` adds `start_date_type`, `primary_completion_date_type`, `completion_date_type` to `trial`, two indexes, and a conservative backfill. | `storage/migrations/` |

### Enums — no change was needed
`models/enums.py` was already correct; an earlier draft of `initiation.py` wrongly treated
`WITHDRAWN` as a `Lifecycle`. `Lifecycle` is {PLANNED, ONGOING, HALTED, ENDED, UNKNOWN} and
`WITHDRAWN` is an `EndReason`; the gate now tests both columns. **Do not rename enum members** —
their own docstring makes the values a public data contract.

### Tests whose expectations the changes legitimately invalidated
`test_storage.py` (schema 5 → 6, migration list), `test_scoring.py::TestBetaPrior` (estimator
renamed; homogeneous data still saturates, now via `prior.clamped`), `test_aggregation.py`
(an unstated termination is no longer attributable: `(1, 2)` → `(1, 1)`).
`test_ctgov.py::test_termination["PI left the institution"]` caught a real error in the first
draft of this patch — it collapsed "reason present but unrecognised" into `NOT_STATED`. A
present-but-unrecognised reason stays `OTHER`; only absent text is `NOT_STATED`; neither is
attributable, and that exclusion lives in `rollups.ATTRIBUTABLE_TERMINATIONS`.

## Backend — new grid contract

`SiteResult` gains two counters, both distinct canonical trials inside the request's time window,
read from `SiteRollup.evidence` (`TrialEvidence.weight > 0`):

* `indicationTrials` — trials for the requested indication at this site
* `generalVolume` — trials across all indications at this site

`criteria[]` is unchanged and still returned in full — it is simply no longer rendered.
`site-intelligence.d.ts` and `openapi.snapshot.json` are updated to match; regenerate with
`npx openapi-typescript http://127.0.0.1:8100/openapi.json -o src/api/site-intelligence.d.ts`
after any further contract change.

## Frontend

* **`ResultsGrid.tsx`** — criterion columns (Exp / Vol / Compl / Comp / Load) removed; the two
  operational counters added; P(top K) rendered as a bar-and-value badge and expected rank as a
  pill. Order is fixed to P(top K) desc, then expected rank asc, and is no longer user-sortable:
  re-sorting by expected rank alone produced the contradictory reading the engine review called
  out, because the two statistics describe different features of one rank distribution.
* **`countries.ts`** (new, generated) — 250 ISO alpha-2 codes with display names and search
  aliases, generated from the backend's own `normalization/data/countries.csv` by
  `scripts/build-countries.mjs`, so the UI can never offer a country the normalizer rejects.
* **`CountrySelect.tsx`** (new) — name-based typeahead with removable chips, full keyboard
  support, and ranking that puts an exact two-letter code first (typing `ES` gives Spain, not
  Estonia) then name prefixes, alias prefixes and substrings. ISO codes never appear in the
  input; `countries[]` in the request is unchanged.
* **`SiteIntelligence.tsx`** — card-based layout, masthead, run bar, cache-state chip.
* **`Skeleton.tsx`** (new) — shimmer rows while a run is in flight and empty states.
* **`site-intelligence.css`** — rewritten around design tokens, `shadow-sm`-style elevation,
  tabular numerals, transitions, and `prefers-reduced-motion`. **Hand-written CSS, not Tailwind** —
  Tailwind is not in `package.json` and adding a build-time dependency would have made the repo
  need a toolchain change before it ran. The class names are unchanged hooks, so dropping
  Tailwind in later is mechanical.

## Running it

```bash
# backend
cd hakase-site-intelligence
pip install -e .                       # or: uv sync
python main.py serve --port 8100        # migration 0006 is already applied to data/site_intelligence.sqlite3

# frontend
cd ../site-intelligence-frontend
pnpm install                            # node_modules is not shipped
pnpm dev                                # http://localhost:5173
```

`node_modules/`, `.venv/`, `__pycache__/` and `data/terminology/source/*.gz` (64 MB of MeSH XML,
needed only to rebuild the index — the built `mesh_index_2026.json.gz` **is** included) were left
out of the archive.

## Not done, and why

* **No `log1p` + min-max normalisation.** It exists as `NormalisationMode.LOG_MINMAX` but is not
  the default and `ranker.rank_sites` does not pass a mode. Switching it changes recommendations
  and needs a point-in-time backtest first.
* **No orthogonalisation of {C1, C2, C5}.** The ρ = 0.86 redundancy between volume and load is
  still present. Removing it changes what the engine recommends and is not a refactor.
* **`vite build` was not run here** — this sandbox has Node 18 and Vite 8 requires Node ≥ 20
  (`styleText` from `node:util`). `tsc --noEmit` is clean and the components render under
  `react-dom/server`, but the production bundle should be built on your Node 20+ machine.
* **C5 still under-counts load for masked-sponsor sites** (18.2% of location rows are masked and
  masking concentrates among the largest sponsors). The fix is a modelling choice.

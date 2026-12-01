# Site Intelligence — Universal Indication Traversal, the Epidemiology Cache, and the Simulation Floor

Engine 0.10.0 · schema_version 8 · written against the tree audited on 2026-11-10
(15,359 canonical sites, 3,863 trials).

Every number in this document was measured on that database. Where a figure is a user-reported
production value rather than something measured here, it says so.

---

## 1. The universal MeSH traversal layer

### 1.1 One containment rule, two call sites

`site_intelligence/models/mesh_tree.py` holds the single rule:

```python
tree_number_matches(tree, prefix)   # is `tree` the node `prefix`, or beneath it?
```

It lives in `models/` because `models/` is the leaf layer — `aggregation` and
`normalization.terminology` both depend on it and must not disagree. They previously carried
two hand-rolled prefix tests that were wrong in opposite directions:

| Old implementation | Failure | Consequence |
|---|---|---|
| `tree.startswith(prefix + ".")` | builds `"C."`, but tree numbers read `C10.228.140` | a whole-category query matched **0** trials |
| `tree.startswith(prefix)` | crosses sibling boundaries | `C04.588.614` matched prefix `C04.58`; `C10.228` matched `C1` |

The rule now is: `tree == prefix`, or `tree` starts with `prefix + "."`, or — when the prefix
is purely alphabetic — `prefix` followed by a digit, because MeSH glues the category letter to
the first level. Both sides are case- and whitespace-normalised, since prefixes are user input
on the CLI (`--tree c10`) and through the API.

### 1.2 What the layer is used for

Three distinct consumers, and the distinction matters:

1. **Ingestion scope** — `scripts/ingest_global_burden.py` expands a `--tree` prefix to its
   descriptor set from the local MeSH index, then queries ClinicalTrials.gov by MeSH id in
   OR-chunks of 50. **No per-branch code exists.** `BRANCH_HINTS` is a label dictionary read
   as `.get(prefix, "")`; a prefix absent from it works identically. Measured with
   `--plan-only` (2021+, interventional, industry):

   | `--tree` | Descriptors | Approx. hits | In `BRANCH_HINTS`? |
   |---|---:|---:|---|
   | C04 Neoplasms | — | — | yes |
   | C14 Cardiovascular | 471 | ~3,643 | yes |
   | C18 Nutritional and Metabolic | 354 | ~3,808 | yes |
   | C19 Endocrine | 171 | ~2,267 | yes |
   | F03 Mental Disorders | 235 | ~2,120 | yes |
   | C20 Immune System | 260 | ~4,256 | **no — still works** |

   C18 and C19 are different branches: Diabetes Mellitus sits at `C18.452.394.750` *and*
   `C19.246`, so "metabolic" coverage needs both.

2. **Query scope** — `resolve_indication()` turns a selected MeSH UI into that descriptor's
   **own dotted tree numbers** and hands them to the ranker, which matches descendants. It
   never emits a bare category letter, so a UI search does not exercise the category branch of
   the matcher; only `--tree C` on the CLI does.

3. **Typeahead counts** — see §1.3.

### 1.3 Why the typeahead count changed

`condition_trial_counts` counts a descriptor's **own tag** only, at any tier. The ranker
matches **descendants** and applies the indication rule of §1.4. The typeahead advertised the
first while the search did the second, so the two could disagree in either direction — a
parent understating itself through missing descendants, or any descriptor overstating itself
through derived tags:

| Descriptor | Coded with it (`storedTrials`) | Matching a search (`matchingTrials`) |
|---|---:|---:|
| D003920 Diabetes Mellitus | 22 | **36** |
| D048909 Diabetes Complications | 1 | **3** |
| D001943 Breast Neoplasms | 243 | **181** |
| D010190 Pancreatic Neoplasms | 80 | **30** |
| D003924 Diabetes Mellitus, Type 2 | 20 | 20 (a leaf, all stated) |
| D003919 Diabetes Insipidus | 0 | **0 — a true zero** |

Both fields are returned. The dropdown shows `matchingTrials`, with the breakdown in the
tooltip. Note it can fall **below** `storedTrials` once §1.4 applies — D001943 Breast
Neoplasms, 243 tagged against 181 matching — because a raw tag count includes derived tags the
search will not honour. A **"0 trials" label is therefore a genuine absence**, not a matching failure: the
four zero rows above are zero on both counts.

`matchingTrials` is computed by `_subtree_groups()` in `api/services.py`, which expands each
suggestion against **only the descriptors that actually tag a trial** — 1,090 of the index's
37,652 here. The naive full-vocabulary scan measured 561 ms; this measures 23 ms, and the
counting query that follows unions trial ids per group (0.7 ms) so that a trial coded at two
levels of one branch is counted once.

Supplementary concepts (rare diseases) are grouped by UI alone. An SCR carries its heading's
tree numbers, so treating it as a subtree root would silently return the whole heading.

### 1.4 The indication rule — what a trial answers for

A trial answers a query only for conditions it **treats**, not for every concept its protocol
mentions. Two independent mechanisms were letting unrelated trials onto leaderboards.

**Mechanism 1 — the registry's derived browse list.** ClinicalTrials.gov publishes
`derivedSection.conditionBrowseModule.meshes` ("Additional Relevant MeSH Terms"), generated
from protocol text. A concept named as a comorbidity or an exclusion criterion lands in it and
arrives as tier `CTGOV_DERIVED`. NCT03945968 is typical: twelve derived comorbidities
(coronary disease, anaemia, asthma, stroke, epilepsy, Parkinson's, arrhythmia, Alzheimer's,
neuromuscular disease, diabetes, COPD, chronic renal insufficiency) against **one** stated
condition, chronic heart failure.

That tier **cannot be discarded**. Measured on the working corpus:

| | Trials | Share |
|---|---:|---:|
| Carry ≥1 `CTGOV_DERIVED` tag | 3,589 | 92.9% |
| Carry ≥1 protocol-stated descriptor | 1,145 | 29.6% |
| Carry **nothing but** derived tags | **2,643** | **68.4%** |

Dropping it outright would silence two thirds of the corpus. The rule is therefore
**prefer, not exclude**: when a trial names conditions of its own
(`EXACT_TERM`/`ENTRY_TERM`/`ABBREVIATION`/`TOKEN_MATCH` — collected as
`PROTOCOL_STATED_TIERS`), only those count; the derived list is used only for trials that
state nothing. Implemented in `_indication_rows()`.

**Mechanism 2 — supplementary concepts inheriting a tree position.** A supplementary concept
record has no tree position of its own and inherits its heading's. `C563326` "Diabetes
Mellitus, Insulin-Dependent, 12" inherits `C18.452.394.750.124`, which sits beneath the
`C18.452.394.750` that a D003920 query expands to — so a rare genetic subtype answers a query
aimed at the common disease. `resolve_indication` already refused to expand an SCR on the
*query* side; `_indication_trees()` now makes the *trial* side symmetric. SCRs still match by
UI, so a deliberate search for one still finds it. MeSH gives descriptors a `D` prefix and
supplementary records a `C` prefix with no exceptions across the 37,652 indexed entries, so the
test needs no extra column. 45 SCRs across 123 condition rows are affected.

**Measured effect** on the reference case and the corpus:

| Query | Matching trials before | After |
|---|---:|---:|
| D003920 Diabetes Mellitus | 51 | **36** |
| NCT05824975 (KEYNOTE-G08) under D003920 | matched | **no longer matches** |

Of the 15 trials removed from the diabetes query, the large majority are multimorbidity
registries, biobanking protocols and postoperative risk-stratification studies — exactly the
class the rule targets.

**The honest cost.** The rule is a heuristic and removes some defensible matches.
NCT00792662, *"Improving Function, Quality of Life, Glycemia in Diabetics With Dementia"*,
states only **Apathy** (`EXACT_TERM`) and carries diabetes, Alzheimer's and dementia as derived
tags. It plainly concerns diabetics, and it is now excluded from a diabetes query. That is the
trade: precision on the leaderboard against recall on trials whose stated-condition field is
thinner than their subject matter. Reverting is a one-line change to `_indication_rows()`, and
the before/after is reproducible by comparing a union-everything match against the current one.

The same rule governs the typeahead (§1.3), so the dropdown cannot advertise a number the
leaderboard will not reproduce. One consequence worth knowing: `matchingTrials` can now be
**lower** than `storedTrials`, not only higher — D000544 Alzheimer Disease shows **2,408**
tagged against **1,947** matching, because 461 of those tags were derived on trials that state
something else.

### 1.5 Evidence lists are a site's record, not its indication matches

A reported "leak" — a bladder-cancer study (NCT05085990) appearing under a Diabetes Mellitus
query — turned out not to be a matching failure at all. That trial carries **three** condition
rows and all three are bladder cancer; it has no diabetes tag of any kind and does not match
D003920 through any path.

It reached the screen because a site's **evidence list is its trial record**, not its
on-indication trials. C2 scores general clinical volume, so `_evidence_ids()` deliberately
returns every trial the site ran, ordered indication-first.

Measured for Tulane University under that query:

| Field | Value | Meaning |
|---|---:|---|
| `indicationTrials` | 1 | C1 evidence — trials matching the requested indication |
| `generalVolume` | 4 | C2 evidence — `sum(1 for e in site.evidence if e.weight > 0)`, i.e. trials carrying non-zero time-window weight |
| `evidenceTotal` | 6 | every trial on record at the site |
| evidence rows returned | 6 | of which **1** is `aligned` |

`generalVolume` (4) is below the row count (6) because two of the listed trials fall outside
the time window and therefore carry zero weight — NCT00017511 and NCT00003257 both started in
the early 2000s. The list is not truncated to the window; the scores are.

The field is **`generalVolume`**. The results grid labels that column "Clinical volume", which
is a display string only — no `clinicalVolume` field exists in the schema.

The defect was presentational: the backend computed `aligned` per (site, trial) in
`TrialEvidence`, but `TrialRef` never carried it, so the UI rendered one undifferentiated list
and the other five rows read as false matches. `TrialRef.aligned` now carries it and
`EvidenceList` badges unaligned rows "other indication". Alignment is a property of
(trial, query) rather than of the site, so it is stamped once per canonical trial and shared
by every site and area that cites it — pinned by
`test_the_same_trial_carries_the_same_flag_everywhere`.

Two invariants follow and are tested: the aligned rows come first, and the number of aligned
rows never exceeds the `indicationTrials` counter the grid shows for the same site.

**Reading rule.** `indicationTrials` is the C1 evidence count; `generalVolume` (shown as
"Clinical volume") is C2. An evidence row badged "other indication" contributes to the second,
not the first — it is why the site scores on volume, not a sign the indication filter failed.
The contract enforces `indication_trials <= general_volume`.

---

## 2. The local epidemiology multi-source cache

### 2.1 Three tables, and why their keys differ from the obvious shape

Migration `0008_prevalence_layers.sql`, schema_version 8.

```
prevalence_source   (source_id)                      one publisher release + its licence
mesh_cause_map      (mesh_ui, source_id)             MeSH -> one source's cause vocabulary
prevalence_estimate (source_id, mesh_ui, country_iso,
                     year, sex, age_group, metric)   one figure
```

* **`mesh_cause_map` is keyed on the pair.** WHO GHE cause codes, IHME GBD integer `cause_id`s
  and Eurostat ICD-10 groupings are disjoint vocabularies; a single-column key would force one
  mapping to stand for all three, which is only correct if they partition disease identically.
* **`prevalence_estimate` carries year and stratum in the key.** Every publisher releases
  multiple years, both sexes plus a combined figure, and several age bands. Without them a new
  vintage silently overwrites the old one and two strata of the same country-year collide.
* **`prevalence_pct` accompanies `metric` and `value`, it does not replace them.** GBD's native
  metric is rate per 100,000 and it also publishes headcounts. `prevalence_pct` is the derived
  column the choropleth reads and is **null** for a `NUMBER` metric; the map refuses to shade
  such a source rather than present a population count as a density.

### 2.2 The crosswalk ships empty, deliberately

`mesh_cause_map` is empty on a fresh checkout. A guessed mapping is indistinguishable
downstream from a reviewed one — both render as an authoritative prevalence beside a ranked
shortlist, and that figure drives enrolment assumptions.

An unmapped descriptor is a **first-class answer**: `GET /v1/epidemiology/{mesh_ui}` returns
**200** with `blocks: []` and the note *"…it is not zero"*, and the panel renders that sentence.
A 404 would invite a retry loop; a zero would be a false negative in a feasibility decision.

### 2.3 Lifecycle — exactly one human step

```
epi seed-sources        machine   register WHO_GHE / IHME_GBD / EUROSTAT (once per environment)
epi worklist            machine   rank unmapped descriptors by trial volume -> CSV
  ... review ...        HUMAN     fill cause_code + match_tier + decided_by, and sign it
epi load-map            machine   refuses any row missing cause_code or match_tier
epi load                machine   stage the estimates from a downloaded publisher file
```

Ordering is enforced by a foreign key: `mesh_cause_map.source_id` references
`prevalence_source`, so a source must be registered before a mapping can point at it.

Effort scales with **indications you choose to map**, not with trials ingested. Ingesting all
of C04 adds no crosswalk work until oncology prevalence matters to a decision.

### 2.4 Licences gate deployment

`prevalence_source.licence` is a required column, surfaced in a footnote badge on every panel.

| Source | Licence as recorded | Consequence |
|---|---|---|
| WHO GHE | CC BY-NC-SA 3.0 IGO (verify per release) | share-alike |
| IHME GBD | Free-of-Charge **Non-commercial** User Agreement | **clear before any pharma/CRO deployment** |
| Eurostat | CC BY 4.0 | attribution |
| WHO ICD-11 | CC BY-ND | derivative crosswalks not redistributable |

### 2.5 The map layer

No world-boundary GeoJSON is bundled — 250 KB–2 MB and its own licensing decision (Natural
Earth is public domain, GADM is not commercially redistributable). `PrevalenceMap` therefore
falls back to circle markers at the 250 bundled country centroids in
`prevalence/centroids.ts` (a few KB, no licence question) — every ISO 3166-1 alpha-2 country,
with no gaps against the selectable country list.

The table is keyed on **alpha-2 only, deliberately**. `PrevalenceEstimate.country_iso` is
constrained to exactly two characters and upper-cased by a validator, and the file readers
translate alpha-3 to alpha-2 at ingest through `alpha2_by_alpha3`, so a three-letter code
cannot reach the component. Dual-keying the table would add unreachable entries to maintain.
The blank-tile symptom once attributed to code-format mismatch was the `centroids = {}`
default-parameter shadowing in `PrevalencePanel`, fixed in v4.5 and pinned by
`markersFor(rows, {}, breaks).length === 0` in `prevalence-check`.

`markersFor()` in `prevalence/scale.ts` is pure and DOM-free so it can be unit tested. Its
scaling is **relative to the largest value in the selected set**:

```
share  = pct / max(pct over selected countries)
radius = 7 + 19 * sqrt(share)        # area, not radius, is proportional
opacity = 0.35 + 0.45 * share
```

Measured for the WHO demo figures (ES 1.180, FR 1.265, US 1.340 per 100k):

| Selection | ES | FR | US |
|---|---|---|---|
| ES alone | r 26.0, α 0.800 | — | — |
| ES + FR | r 25.35, α 0.770 | r 26.0, α 0.800 | — |
| ES + FR + US | r 24.83, α 0.746 | r 25.46, α 0.775 | r 26.0, α 0.800 |

Two properties follow, and both matter when reading the map:

* **Order is always preserved** — a higher prevalence never draws a smaller circle.
* **Size is comparable only within one selection.** Spain is the largest circle alone and the
  smallest of three. More importantly, when values are close — these three span 13% — the
  encoding spans radii 24.8–26.0 of a 7–26 range and opacity 0.746–0.800 of a 0.35–0.80 range,
  which the eye cannot resolve. **For similar prevalences the sidebar table carries the
  information, not the map.** Anchoring the scale at a fixed domain instead of the set maximum
  would make sizes comparable across selections; that is a design change, not a defect, and has
  not been made.

---

## 3. The simulation floor

### 3.1 Where the time goes

Profiled on the real path (`rank_sites`, Alzheimer's + US, 5-year window):

```
run_smaa                 ~78%     of which _tie_blocks 1.34 s, argsort 0.77 s
database + rollups       ~22%     fixed overhead ~0.78 s
```

SMAA is pure in-memory NumPy after the fetch, chunked at `CHUNK = 500` draws.

### 3.2 Draws, and why 4,000 is the floor

Cold-run seconds against a 1,189-candidate pool (measured on an 8,161-site corpus — a smaller
database than production, so treat these as a floor):

| Draws | Cold run | Top-10 membership vs the 10,000-draw reference | Max P(top 10) drift |
|---:|---:|---|---:|
| 10,000 | 4.06 s | reference | — |
| **4,000** | **2.11 s** | **10/10 identical** | 0.60 pp |
| 2,000 | 1.42 s | 10/10 identical | 0.99 pp |
| 1,000 | 1.10 s | 10/10 identical | 1.44 pp |

**Shortlist membership does not change.** Only internal ordering shifts, by well under a
percentage point at 4,000 draws. Acceptability is a binomial proportion, so its standard error
is `sqrt(p(1-p)/draws)` — 0.79 pp at p=0.5 and 4,000 draws, against shortlist gaps that are
typically 5–10 pp.

Below 4,000 the saving is small (0.7 s from 4,000 to 2,000) while drift grows, which is why
4,000 is a floor rather than a target to push past.

### 3.3 What does NOT help

SQLite maintenance is **not** a lever:

* every hot-path index already exists — `ix_condition_mesh`, `ix_location_{trial,city,site,class}`,
  `ix_trial_{start,status,initiation,staleness,results_posted}`, `ix_site_{city,canonical}`,
  four on `area_trial`;
* `journal_mode` is already WAL;
* `VACUUM` had 55 reclaimable pages of 14,596 (0.38%);
* `ANALYZE` — `sqlite_stat1` was absent, so run it once after a bulk ingest, but the measured
  effect was 1.43 s → 1.38 s, about 3% and inside run-to-run noise.

### 3.4 What does

1. **`draws = 4,000`** (§3.2) — the largest single win, with no change to the shortlist.
2. **The run cache.** Identical request + unchanged `data_version` returns the stored run; the
   UI marks it "cached run". Engine version is part of the cache key, so an upgrade invalidates
   correctly.
3. **Candidate count, not row count.** Country and window filters run *before* SMAA. A narrower
   window is a performance control as well as an analytical one.
4. **`_confidence_factors` is still unchunked** — it broadcasts 1000×n per shortlisted
   candidate and becomes the binding constraint past roughly 30,000 candidates. A full
   C04 + C14 + C18/C19 corpus will reach that.

### 3.5 Interaction with "More than 10 years"

`TimeWindowMode.NONE` removes the lower bound, so it **widens the candidate pool** and is the
slowest window by construction. On a large indication, pair it with `draws = 4,000`. The three
layers interact in exactly one place: the window decides which trials are in scope, traversal
decides which are on-indication, and SMAA cost scales with the candidates that survive both.

---

## 4. Invariants worth keeping

| Invariant | Enforced by |
|---|---|
| A category prefix matches its descendants, a sibling boundary does not | `models/mesh_tree.py`, 17 cases in `test_tree_matching.py` |
| Typeahead count equals what a search returns | `_subtree_groups`, 11 cases in `test_condition_counts.py` |
| A trial answers only for conditions it treats | `_indication_rows`/`_indication_trees`, 14 cases in `test_indication_rule.py` |
| Evidence rows declare whether they match the indication | `TrialRef.aligned`, 5 cases in `test_evidence_alignment.py` |
| Demo prevalence data is unmistakably demo | `scripts/seed_prevalence.py`, 10 cases in `test_seed_prevalence.py` |
| An unmapped indication returns 200 + a note, never a zero | `epidemiology/query.py`, `test_epidemiology.py` |
| An unreviewed crosswalk row cannot enter the table | `epi load-map` |
| A source's licence travels with its figures | `prevalence_source.licence`, required |
| Absent country ≠ low prevalence | hatched fill / no marker, `prevalence-check` |
| A `NUMBER` metric is never shaded | `PrevalenceMap` guard |
| "No rows for these countries" is not reported as a metric problem | `PrevalenceMap` empty-metric branch |
| Shortlist membership is stable at 4,000 draws | §3.2 |

# Execution Guide — v4.6 on a Linux laptop

Two terminals. Backend on `127.0.0.1:8100`, frontend on `localhost:5173`.
Paths assume the repository root containing `hakase-site-intelligence/` and
`site-intelligence-frontend/`.

---

## 0. Prerequisites, once

```bash
python --version      # needs >= 3.12
node --version        # needs >= 20 for `vite build`; 18 is fine for `vite dev`
pnpm --version        # or npm
```

---

## 1. Backend — install and migrate

```bash
cd hakase-site-intelligence
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

If `pip install -e .` fails with
`module 'hatchling.build' has no attribute 'prepare_metadata_for_build_editable'`,
the build backend in that interpreter is too old. Either upgrade it:

```bash
pip install -U hatchling pip
```

…or skip the editable install and put the repository on the path directly:

```bash
echo "$PWD" > "$(python -c 'import sysconfig;print(sysconfig.get_paths()["purelib"])')/hakase_si.pth"
python -c "import site_intelligence; print('ok')"
```

Then migrate. This applies `0008_prevalence_layers.sql` if it has not run, and is safe on an
existing database:

```bash
python main.py db init
python main.py db status          # expect schema_version 8
python main.py db check           # integrity + foreign keys
```

Run the tests before changing anything, so a later failure is attributable:

```bash
python -m pytest tests/ -q        # expect 536 passed
```

---

## 2. Apply this round's changes

If you are merging the patches by hand rather than taking the archive, the touched files are:

```
hakase-site-intelligence/
  site_intelligence/api/schemas.py                    + matching_trials
  site_intelligence/api/services.py                   + _subtree_groups, memoised name scan
  site_intelligence/storage/repository.py             + 2 abstract methods
  site_intelligence/storage/sqlite_repository.py      + tagged_descriptor_uis,
                                                        condition_trial_counts_for_groups
  site_intelligence/normalization/terminology/mesh_index.py   + normalized_names (memoised)
  tests/site_intelligence/conftest.py                 + repo_with_conditions fixture
  tests/site_intelligence/test_condition_counts.py    NEW (11 tests)
  site_intelligence/models/enums.py                   + PROTOCOL_STATED_TIERS
  site_intelligence/aggregation/facts.py              + _indication_rows, _indication_trees
  tests/site_intelligence/test_indication_rule.py     NEW (14 tests)
  site_intelligence/delivery/contracts.py             + TrialRef.aligned
  site_intelligence/api/services.py                   + aligned_ids stamping (2 call sites)
  scripts/seed_prevalence.py                          NEW demo seeder
  tests/site_intelligence/test_evidence_alignment.py  NEW (5 tests)
  tests/site_intelligence/test_seed_prevalence.py     NEW (10 tests)

site-intelligence-frontend/
  src/components/site-intelligence/SiteIntelligence.tsx   countries [], window NONE, label
  src/api/site-intelligence.d.ts                          REGENERATED — do not hand-edit
  src/api/openapi.snapshot.json                           REGENERATED
  scripts/render-check.tsx                                + 7 assertions
```

**No database migration is required for any of it.** `TimeWindowMode.NONE` has existed since
the first migration and `ApiTimeWindow.mode` already accepted it; "More than 10 years" is a
frontend change that selects a mode the backend already implements.

---

## 3. Start the backend

```bash
cd hakase-site-intelligence
SITE_INTEL_ALLOW_ANONYMOUS=1 python main.py serve        # docs at http://127.0.0.1:8100/docs
```

Drop `SITE_INTEL_ALLOW_ANONYMOUS=1` and set `SITE_INTEL_API_KEYS` for anything but local work.

Smoke-test the two behaviours that changed:

```bash
# tree-inclusive counts: storedTrials vs matchingTrials
curl -s 'http://127.0.0.1:8100/v1/conditions/search?q=Diabete&limit=8' \
  | python -m json.tool | grep -E '"(meshUi|label|storedTrials|matchingTrials)"'

# all-history window
curl -s -X POST http://127.0.0.1:8100/v1/recommendations \
  -H 'content-type: application/json' \
  -d '{"conditionText":"x","meshUis":["D000544"],"countries":["ES"],
       "shortlistSize":10,"evidenceLimit":3,"timeWindow":{"mode":"NONE"}}' \
  | python -c 'import json,sys; d=json.load(sys.stdin); print(d["run"]["timeWindowDescription"])'
# -> all history to YYYY-MM-DD by start_date
```

---

## 4. Regenerate the typed client

Required, because `ConditionOption` gained a field. Run it with the backend up:

```bash
cd site-intelligence-frontend
curl -s http://127.0.0.1:8100/openapi.json | python -m json.tool > src/api/openapi.snapshot.json
npx openapi-typescript src/api/openapi.snapshot.json \
    -o src/api/site-intelligence.d.ts --default-non-nullable false
npx tsc --noEmit -p tsconfig.json          # must be clean
```

`site-intelligence.d.ts` is generated. Never edit it by hand — the prevalence module aliases
these types precisely so a schema change breaks the build instead of silently reading a field
the API no longer sends.

---

## 5. Start the frontend

```bash
cd site-intelligence-frontend
pnpm install
pnpm dev                                  # http://localhost:5173
```

The homepage now opens with **no country selected** and the "Rank sites" button disabled until
you choose an indication and at least one country.

---

## 6. Grow the corpus (any branch, no new code)

```bash
cd hakase-site-intelligence

# always look before you pull
python scripts/ingest_global_burden.py --tree C14 --since 2021-01-01 --plan-only

# then ingest; repeat --tree for several branches
python scripts/ingest_global_burden.py --tree C14 --tree C18 --tree C19 --since 2021-01-01

# required follow-ups
python main.py ingest link
python main.py sites resolve
python main.py db status
```

**For the "0 trials" terms specifically.** A zero means no stored trial is coded with that
descriptor *or anything beneath it*. To fetch them on demand, ingest the branch that contains
them rather than the leaf — the leaf's own tree node is usually childless:

```bash
# Diabetes Insipidus D003919 sits under C10 and C19; gestational diabetes under C13 and C19
python scripts/ingest_global_burden.py --tree C19 --since 2021-01-01 --plan-only
python scripts/ingest_global_burden.py --tree C19 --since 2021-01-01
python main.py ingest link && python main.py sites resolve
```

To confirm a specific descriptor afterwards:

```bash
curl -s 'http://127.0.0.1:8100/v1/conditions/search?q=Diabetes%20Insipidus&limit=3' \
  | python -m json.tool | grep -E '"(meshUi|matchingTrials)"'
```

If it is still 0 after ingesting its branch, the registry genuinely has no 2021+ industry
interventional trial coded to it — widen with `--since 2015-01-01`, `--all-sponsors` or
`--all-study-types` before concluding anything.

Leave `--require-actual-start` and `--exclude-withdrawn` **off**. They discard records
permanently and `ingest updates` cannot recover them once the watermark passes; v4 already
applies both rules at scoring time in `aggregation/initiation.py`, which is the correct layer.

---

## 7. Tune the simulation after a large ingest

```bash
# one-off, worth it after a bulk load; effect is small (~3%)
python -c "import sqlite3,os; c=sqlite3.connect(os.environ.get('SITE_INTEL_DB','data/site_intelligence.sqlite3')); c.execute('ANALYZE'); c.commit()"

# measure YOUR corpus before fixing the draw count
time python main.py rank --mesh D000544 --country US --draws 10000 --shortlist 10 >/dev/null
time python main.py rank --mesh D000544 --country US --draws 4000  --shortlist 10 >/dev/null
```

Shortlist membership is unchanged at 4,000 draws; only internal ordering moves, by under a
percentage point. Do not reach for `VACUUM` — it had 0.38% to reclaim here, and the simulation
is in-memory NumPy that SQLite state cannot affect.

---

## 8. Epidemiology panel — from the fallback notice to a shaded map

The panel shows *"No prevalence data for this indication… it is not zero"* until the crosswalk
has a row for that descriptor. That is correct behaviour, not a failure.

```bash
cd hakase-site-intelligence
python main.py epi seed-sources                                   # once per environment
python main.py epi worklist --out crosswalk.csv --top 60          # ranked by trial volume
#   --- fill cause_code, match_tier (EXACT|BROADER|NARROWER|MANUAL), decided_by ---
python main.py epi load-map --file crosswalk.csv
python main.py epi load --source-id WHO_GHE --reader who_ghe \
    --file <downloaded-ghe-export.csv> --countries <alpha3_alpha2.csv>
python main.py epi show D000544 --country ES --country US
```

To see a working map immediately without a real crosswalk, seed the demo data. The script
**refuses the configured production database** unless you pass `--force`:

```
python scripts/seed_prevalence.py --db /tmp/demo.sqlite3
#   2 sources · 10 cause mappings · 200 estimates
#   countries US IN ES DE FR GB IT JP CA BR · years 2019 + 2021 · RATE_PER_100K
SITE_INTEL_DB=/tmp/demo.sqlite3 SITE_INTEL_ALLOW_ANONYMOUS=1 python main.py serve
python scripts/seed_prevalence.py --db /tmp/demo.sqlite3 --clear    # removes only demo rows
```

Every row is signed `DEMO_NOT_REVIEWED`, cause codes are prefixed `DEMO_`, and each licence
string contains "DEMO DATA". The two sources disagree on purpose, so the side-by-side panel
has something to show.

The older CSV fixture still works if you want to exercise the file readers themselves:

```bash
python main.py epi --db /tmp/demo.sqlite3 add-source \
    --source-id WHO_GHE_DEMO --source-name "WHO GHE (demo fixture)" --vintage 2021 \
    --licence "CC BY-4.0, attribution required" --url https://www.who.int/data/gho
python main.py epi --db /tmp/demo.sqlite3 load-map \
    --file data/samples/prevalence_demo/crosswalk.csv
python main.py epi --db /tmp/demo.sqlite3 load --source-id WHO_GHE_DEMO --reader who_ghe \
    --file data/samples/prevalence_demo/who_ghe.csv \
    --countries data/samples/prevalence_demo/countries.csv
SITE_INTEL_DB=/tmp/demo.sqlite3 SITE_INTEL_ALLOW_ANONYMOUS=1 python main.py serve
```

Then search **Alzheimer Disease (D000544)** with Spain, France and the United States.

---

## 9. Full verification

Backend:

```bash
cd hakase-site-intelligence && python -m pytest tests/ -q        # 536 passed
```

Frontend SSR harnesses — these need a **live API on port 8100**:

```bash
cd site-intelligence-frontend
npx tsc --noEmit -p tsconfig.json
ESB=$(ls -d node_modules/.pnpm/esbuild@*/node_modules/esbuild/bin/esbuild | head -1)
for f in render-check evidence-check prevalence-check; do
  "$ESB" scripts/$f.tsx --bundle --platform=node --format=esm --jsx=automatic \
      --external:react --external:react-dom --outfile=.check.mjs --log-level=warning
  node .check.mjs                      # run from the frontend root: render-check reads src/
done
rm -f .check.mjs
```

Expected: render-check **22/22**, evidence-check **15/15**, prevalence-check **21/21**.

`prevalence-check` asserts against a two-source seed (`WHO_GHE_2021` + `IHME_GBD_2021`). On a
database carrying only the demo fixture it reports a block-count mismatch — that is the
fixture assumption, not a regression.

`tsx` fails in some sandboxes with `EPERM` on its IPC pipe; the esbuild bundle above is the
route that works everywhere.

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Prevalence panel shows the fallback notice | `mesh_cause_map` has no row for that descriptor | §8 — this is by design |
| Prevalence map draws tiles but no circles | centroid table not reaching `PrevalenceMap` | fixed in v4.5; do not pass `centroids={}` |
| `ModuleNotFoundError: site_intelligence` in a subprocess | editable install missing | §1 `.pth` fallback |
| `vite build` fails, `vite dev` works | Node < 20 | upgrade Node, or develop on `dev` |
| Typeahead feels slow on the first keystroke only | one-off memoisation of 37,652 names (~400 ms) | expected; warm requests are ~31 ms |
| "No site meets the criteria" with a populated database | indication genuinely absent in those countries | widen countries, window, or ingest the branch |
| A trial you expected is missing from a leaderboard | its condition is a derived tag and the trial states something else | see §1.4 of the architecture doc; revert is one line in `_indication_rows` |
| An unrelated trial appears in a site's evidence list | expected — the list is the site's trial record (C2 volume), ordered indication-first | rows outside the indication are badged "other indication"; see §1.5 |
| Prevalence map blank but the sidebar names a source | no estimate staged for the selected countries | `scripts/seed_prevalence.py`, or stage the real source |
| `matchingTrials` is lower than `storedTrials` | expected — raw tags include derived ones | not a defect |

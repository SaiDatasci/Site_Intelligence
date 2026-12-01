# Runner Blueprint — Hakase Site Intelligence (engine 0.10.0)

Every command below was taken from the CLI's own `--help` output in this tree, not from
documentation. Anything I could not execute in my sandbox is marked **[not run here]** with the
reason. Paths assume the repository root
`~/Site_New/Hakase_Clinical/Site_Intelligence/`.

---

## 0. Prerequisites

| Component | Requirement | Where it is declared |
|---|---|---|
| Python | **≥ 3.12** | `pyproject.toml: requires-python` |
| Backend deps | pydantic ≥2.7 <3, numpy ≥1.26, fastapi ≥0.110, uvicorn[standard] ≥0.29 | `requirements.txt`, `pyproject.toml` |
| Backend dev deps | pytest ≥8, ruff ≥0.5, httpx ≥0.27 | `pyproject.toml [project.optional-dependencies] dev` |
| Node | **≥ 20** | Vite 8 imports `styleText` from `node:util` (Node 20.12+). Node 18 fails at `vite build`. |
| Package manager | pnpm (a `pnpm-lock.yaml` is committed) | `site-intelligence-frontend/` |

**scipy is NOT a dependency.** `scoring/criteria.py` uses it when present (exact `beta.ppf`,
bounded optimiser) and falls back to numpy + `math.lgamma` otherwise. Both paths are exercised;
the fallback recovers the same prior strength to two decimals. Do not add scipy to satisfy the
engine — only `pip install -e ".[dev]"` test runs benefit.

---

## 1. Backend — install

```bash
cd ~/Site_New/Hakase_Clinical/Site_Intelligence/hakase-site-intelligence

# Option A — uv (a uv.lock is committed)
uv sync

# Option B — pip, editable. REQUIRED for the test suite: tests/site_intelligence/
# test_standalone.py spawns `python main.py --version` as a subprocess, which fails with
# ModuleNotFoundError unless the package is importable from outside the repo root.
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

After an editable install the console script is available as well:

```bash
site-intel --help          # identical to: python main.py --help
site-intel --version       # 0.10.0
```

---

## 2. Configuration

Resolution order is **CLI flag → environment variable → config file → built-in default**
(`site_intelligence/config.py`). Inspect the effective result before anything else:

```bash
python main.py config
```

```
engine version : 0.10.0
config file    : …/site_intelligence.toml
database       : …/data/site_intelligence.sqlite3
MeSH index dir : …/data/terminology
MeSH source dir: …/data/terminology/source
transport      : auto
```

| Variable | Effect |
|---|---|
| `SITE_INTEL_CONFIG` | path to an alternative TOML (default `./site_intelligence.toml`) |
| `SITE_INTEL_DB` | database path |
| `SITE_INTEL_DATA_DIR` | base data directory |
| `SITE_INTEL_MESH_DIR` | directory holding `mesh_index_YYYY.json.gz` |
| `SITE_INTEL_MESH_SOURCE` | directory holding NLM `descYYYY.xml(.gz)` / `suppYYYY.xml(.gz)` |
| `SITE_INTEL_TRANSPORT` | `auto` \| `urllib` \| `curl` (auto falls back to curl on HTTP 403) |
| `SITE_INTEL_API_KEYS` | comma-separated keys for read endpoints |
| `SITE_INTEL_ADMIN_KEYS` | comma-separated keys for `/v1/admin/*` |
| `SITE_INTEL_ALLOW_ANONYMOUS` | `1` — local development only; bypasses key checks |

API keys are **never** written to `site_intelligence.toml`; the file says so explicitly.

---

## 3. Database

```bash
python main.py db init                 # create or migrate; idempotent
python main.py db status               # schema version, row counts, recent runs
python main.py db check                # integrity_check + foreign_key_check
```

Migration **0006** (`storage/migrations/0006_initiation_flags.sql`) is already applied to the
bundled database. Verified here:

```
schema_version              : 6
latest_migration_available  : 6
raw_record / trial          : 2564 / 2564
site                        : 8161
trial_location              : 20295   (NAMED 17670 · MASKED 2576 · COUNTRY_ONLY 49)
area_trial                  : 17392
distinct_city_keys          : 2414
```

Migrations are checksum-verified: editing an applied `.sql` file makes the next `db init` refuse
to run (`test_modified_migration_is_refused`). To re-apply 0006 on another copy:

```bash
sqlite3 data/site_intelligence.sqlite3 < site_intelligence/storage/migrations/0006_initiation_flags.sql
sqlite3 data/site_intelligence.sqlite3 "PRAGMA table_info(trial);" | grep -c date_type   # expect 3
```

Always snapshot first — the file is ~59 MB and the DDL is not reversible:

```bash
cp data/site_intelligence.sqlite3 data/site_intelligence.sqlite3.pre0006
```

---

## 4. MeSH terminology index

Required by the indication typeahead and by `--mesh` lookups. The built index
(`data/terminology/mesh_index_2026.json.gz`, 2.7 MB) ships with the archive; the 64 MB of NLM
source XML does not.

```bash
python main.py mesh info                              # index metadata
python main.py mesh match "Ovarian cancer"            # try the matcher
python main.py mesh build                             # rebuild from data/terminology/source/
python main.py mesh validate  --help                  # precision per tier vs expected UIs
python main.py mesh abbreviations                     # audit the curated abbreviation table
python main.py mesh match-file --help                 # batch-match a CSV column
```

To rebuild, place `desc2026.xml(.gz)` and optionally `supp2026.xml(.gz)` in
`data/terminology/source/` first — they are downloaded from the NLM, not from this repo.

---

## 5. Ingestion

```bash
# incremental fetch by condition; advances the watermark for that scope (CT.gov)
python main.py ingest updates --cond "Alzheimer" --since 2021-01-01

# specific trials
python main.py ingest nct NCT06387940 NCT06387941           # shortcut for --registry ctgov fetch
python main.py ingest --registry ctis fetch 2023-510525-15-00

# offline import of saved API responses
python main.py ingest files --dir data/samples/ctgov

# re-normalise stored raw payloads after a normaliser change — NO network
python main.py ingest reprocess

# recompute cross-registry canonical groups
python main.py ingest link

# inspect
python main.py ingest show NCT06387940
python main.py ingest issues --run <RUN_ID>
```

Two behaviours worth knowing before you script this:

* **The watermark only advances for `updates`.** `files`, `fetch` and `nct` deliberately do not
  move it — otherwise the next incremental run would skip everything older than the records you
  imported (`pipeline.run(advance_watermark=...)`).
* **Site resolution and cross-registry linkage run automatically at the end of every ingestion**,
  including a failed one (`pipeline._resolve_sites()` then `pipeline._link()`), so partial data is
  never left unresolved.

**After deploying the v4 patches you must `ingest reprocess`.** The termination classifier and the
rollup attribution rules changed, so stored `termination_category` values and every downstream
completion record are stale until the raw payloads are re-normalised.

---

## 6. Site entity resolution

```bash
python main.py sites resolve                          # re-run resolution now
python main.py sites review --country ES              # pairs awaiting a human decision
python main.py sites review --city "ES|barcelona"
python main.py sites merged --country ES              # canonical sites with the most merged records
python main.py sites show site_<id>                   # the canonical site and everything merged into it
python main.py sites approve site_A site_B --note "same campus"
python main.py sites reject  site_A site_B --note "different hospitals, shared saint name"
```

Decisions are stored **by name key**, re-derived from the raw names under the current rules
(`linkage.site_resolution.current_decisions`), so improving the name rules never discards a human
decision. `reject` also undoes an automatic `AUTO_INSTITUTE` campus link.

Every decision changes `data_version`, which invalidates the API's run cache (see §9).

---

## 7. Reports and ranking from the CLI

```bash
python main.py report summary --country ES
python main.py report sites   --mesh D000544 --country ES
python main.py report cities  --mesh D000544 --country ES --years 5

python main.py rank --mesh D000544 --country ES
python main.py rank --mesh D000544 --country US --shortlist 20 --show 30
python main.py rank --mesh D000544 --country ES --prefer alignment>volume --prefer completion>load
python main.py rank --tree C04 --country FR --half-life 3 --json ranking.json
```

Shared scope/window flags (`report` and `rank`):

| Flag | Meaning |
|---|---|
| `--country XX` | ISO alpha-2, repeatable; default = everything stored |
| `--mesh D000544` | MeSH UI; descendants match; needs the index |
| `--tree C10.228.140.380` | MeSH tree number; no index needed |
| `--years 5` (default) / `--half-life 3` / `--all-history` | `TimeWindowMode` HARD / DECAY / NONE |
| `--anchor YYYY-MM-DD` | as-of date for leakage-free back-testing |
| `--basis start \| overlap \| completion \| updated` | `TimeBasis` |
| `--exclude-non-disease` | drop healthy-volunteer / BE studies |

`rank`-only: `--shortlist K`, `--show N`, `--min-aligned N`, `--draws`, `--seed`, `--prefer A>B`
(ordinal weight constraint, applied by rejection sampling on the simplex), `--json PATH`.

> **`--half-life` selects DECAY mode.** Before v4 that silently clamped the completion prior to its
> strength ceiling of 200 and flattened C3 to a 0.03-wide band. Fixed, but see §11.

---

## 8. Run the API

```bash
# local development, no keys
SITE_INTEL_ALLOW_ANONYMOUS=1 python main.py serve --port 8100

# with keys
SITE_INTEL_API_KEYS="reader-key" SITE_INTEL_ADMIN_KEYS="admin-key" \
  python main.py serve --host 0.0.0.0 --port 8100 --workers 2

python main.py serve --reload            # development only
python main.py serve --log-level debug
```

Interactive docs at `http://127.0.0.1:8100/docs`. Each worker holds **its own** LRU cache and MeSH
index — `cache_runs = 64`, `max_concurrent_runs = 2` per worker (`site_intelligence.toml [api]`).

Endpoints (`api/app.py` mounts everything except `/health` under `/v1`):

| Method | Path | Auth |
|---|---|---|
| GET | `/health` | none |
| GET | `/v1/meta` | reader |
| GET | `/v1/conditions/search?q=&limit=&allCategories=` | reader |
| POST | `/v1/recommendations?limit=` | reader |
| GET | `/v1/recommendations/{runId}/map` | reader |
| POST | `/v1/areas?limit=&sort=competition\|activity\|recruiting` | reader |
| GET | `/v1/trials/{trialRef}` | reader |
| GET | `/v1/sites/{siteId}?offset=&limit=` | reader |
| GET | `/v1/admin/site-review` | **admin** |
| POST | `/v1/admin/site-decisions` | **admin** |

Smoke it:

```bash
curl -s localhost:8100/health | jq .
curl -s -H "X-API-Key: reader-key" "localhost:8100/v1/conditions/search?q=alzheimer&limit=3" | jq .
curl -s -H "X-API-Key: reader-key" -H 'Content-Type: application/json' \
  -X POST "localhost:8100/v1/recommendations?limit=5" -d '{
    "conditionText":"Alzheimer Disease","meshUis":["D000544"],"countries":["ES"],
    "shortlistSize":10,"evidenceLimit":3,
    "timeWindow":{"mode":"HARD","lengthYears":5}}' | jq '.sites[] | {name, indicationTrials, generalVolume, p: .smaa.topKAcceptability}'
```

`X-Cache: MISS` on the first call and `HIT` on an identical repeat; `X-Run-Id` carries the run id
that `/map` needs.

---

## 9. Frontend

```bash
cd ../site-intelligence-frontend
pnpm install                                   # node_modules is not in the archive

# the browser never holds the API key: Vite proxies /si-api → the API and injects it server-side
SITE_INTEL_API_URL=http://127.0.0.1:8100 SITE_INTEL_API_KEY=reader-key pnpm dev
# → http://localhost:5173
```

Neither variable carries a `VITE_` prefix, so Vite cannot leak them into browser code
(`vite.config.ts`). In production, do the same in your gateway: forward `/si-api/*` and add the key.

```bash
pnpm build        # tsc && vite build          [not run here: sandbox has Node 18, Vite 8 needs ≥20]
pnpm preview

# regenerate the typed client after any contract change
npx openapi-typescript http://127.0.0.1:8100/openapi.json -o src/api/site-intelligence.d.ts

# regenerate the country vocabulary from the backend CSV
node scripts/build-countries.mjs
```

---

## 10. Verification — exactly what I ran in this tree

```bash
# backend: full suite
cd hakase-site-intelligence && pip install -e ".[dev]" && python -m pytest tests/ -q
#  → 447 passed (464 after the evidence-tab feature adds test_evidence_fields.py)

# only the engine invariants
python -m pytest tests/site_intelligence/test_engine_invariants.py -q

# frontend typecheck
cd ../site-intelligence-frontend
node node_modules/typescript/bin/tsc --noEmit -p tsconfig.json
#  → clean

# frontend SSR check against a LIVE API on this repo's own database (15 assertions)
#  NOTE: start the API and run the check in the SAME shell — see §11.
(cd ../hakase-site-intelligence && SITE_INTEL_ALLOW_ANONYMOUS=1 \
   SITE_INTEL_DB=data/site_intelligence.sqlite3 \
   python -m uvicorn --factory site_intelligence.api.app:create_app \
   --host 127.0.0.1 --port 8137 &) ; sleep 8
node node_modules/.pnpm/esbuild@*/node_modules/esbuild/bin/esbuild scripts/render-check.tsx \
  --bundle --platform=node --format=esm --jsx=automatic \
  --external:react --external:react-dom --outfile=.render-check.mjs
node .render-check.mjs
#  → 15/15 PASS
```

`scripts/render-check.tsx` asserts, against a real `POST /v1/recommendations` response, that the
grid renders the two operational counters, does **not** render the criterion columns, renders
P(top K) and expected rank as badges, and is ordered by P(top K) descending — plus the country
typeahead behaviours (`spa`→Spain, `ES`→Spain not Estonia, `USA`→United States, 250 codes).

`scripts/smoke.tsx` is a **different** harness: it asserts against a 6-trial fixture database on
port 8124 and will fail against the production database. Do not point it at `data/site_intelligence.sqlite3`.

---

## 11. Operational gotchas

1. **`ingest reprocess` is mandatory after deploying v4.** Stored termination categories and
   completion records are stale otherwise.
2. **Bump `ENGINE_VERSION` with every scoring change.** It is hashed into the run cache key
   (`api/state.py: cache_key`); a fix shipped without a bump is served from cache. `pyproject.toml`
   `version` and `site_intelligence/__init__.py` `ENGINE_VERSION` are both 0.10.0 — keep them
   aligned.
3. **The run cache now includes the resolved anchor date.** Before v4, omitting `timeWindow`
   serialised as `null` in the key while the server resolved it to today, so yesterday's run was
   served today.
4. **Global requests are batch work, not API calls.** Measured on synthetic pools with the patched
   engine: 3,069 alternatives → 9 s / 188 MB; 30,000 → 102 s / 1.8 GB; 100,000 → ~407 s at 10,000
   draws / 6.1 GB. `_confidence_factors` is not chunked and broadcasts `1000 × n` per shortlisted
   candidate. With `max_concurrent_runs = 2` that is a multi-GB spike.
5. **`shortlistSize` is an absolute threshold on a request-dependent pool.** Top-10 of a 430-site
   Spanish pool is the top 2.33%; top-10 of a 3,776-site ES+US pool is the top 0.26% — the same site
   finds P(top 10) ~9× harder to earn. `topKAcceptability` is not comparable across requests.
6. **Sandbox-specific, for anyone reproducing my verification:** each shell invocation here was
   network-isolated, so a server started in one call was unreachable from the next — start the
   server and the client in the same shell. `tsx` failed with `EPERM` on its IPC pipe, hence the
   esbuild bundle. Extracting the project zip broke pnpm's symlink farm and had to be repaired
   before `tsc` would resolve `@types/node`.

# Hakase Site Intelligence

Standalone service that ranks clinical-trial sites from public registry data
(ClinicalTrials.gov and the EU CTIS), using open taxonomies (MeSH) and a transparent,
uncertainty-aware ranking (SMAA, with a learning-to-rank model added once validated).

**Status: v0.9.1 — Steps 1–9 complete** (models & contracts · MeSH · storage · ClinicalTrials.gov ·
CTIS & cross-registry linkage · aggregation · site entity resolution · SMAA scoring · HTTP API).
Next: 9b gazetteer for map coordinates · Step 10 Model A (learning-to-rank) in shadow mode.

## Repository layout

```
hakase-site-intelligence/
├── main.py                      single entry point:  python main.py <group> <command>
├── site_intelligence.toml       configuration (paths, ingestion settings)
├── pyproject.toml               package metadata, dependencies, `site-intel` command
├── requirements*.txt            pip equivalents of pyproject dependencies
├── data/                        runtime data — git-ignored
│   ├── terminology/source/      put NLM descYYYY.xml(.gz) and suppYYYY.xml(.gz) here
│   ├── terminology/             built MeSH index (mesh_index_YYYY.json.gz)
│   └── site_intelligence.sqlite3
├── site_intelligence/
│   ├── cli.py · config.py       entry point dispatcher · settings (TOML + environment)
│   ├── models/                  canonical schemas: trials, locations, sites, investigators, time window
│   ├── acquisition/             HTTP transport (urllib → curl fallback), API clients, file readers
│   ├── registries/              adapters: ctgov/ and ctis/ (extractor + vocabulary each)
│   ├── normalization/           SourceRecord → TrialRecord · terminology/ (MeSH) · site name keys
│   ├── storage/                 SQLite repository + numbered SQL migrations
│   ├── linkage/                 site entity resolution (+ review CLI)
│   ├── ingestion/               pipeline: fetch → raw store → normalise → store → resolve → link
│   ├── aggregation/             site and city rollups over canonical trials (+ report CLI)
│   ├── scoring/                 SMAA ranking over criteria C1–C5 (+ `rank` CLI)
│   ├── api/                     HTTP API (FastAPI): routes, services, auth, caching (+ `serve`)
│   ├── delivery/                API contracts (camelCase, OpenAPI), links, serialisers
│   └── (next) ml/
└── tests/site_intelligence/     437 tests, incl. real ClinicalTrials.gov and CTIS records
```

Site identity: registry name variants are resolved to canonical sites in two layers (a deterministic
name key, then matching within a city on distinguishing words, with a human review queue —
`main.py sites review`). Review decisions are stored with the raw site names, so they survive any
later change to the name rules.

Dependencies flow one way: `models` ← `normalization` ← `registries` ← `ingestion`, and every layer
depends only on those beneath it. The package imports nothing outside itself (enforced by a test).

## Setup

```bash
uv sync --extra dev                      # or:  python -m venv .venv && pip install -e ".[dev]"
uv run pytest                            # expect 437 passed
uv run python main.py config             # check paths
uv run python main.py db init
```

## MeSH (open taxonomy)

Download from NLM (https://www.nlm.nih.gov/databases/download/mesh.html) into
`data/terminology/source/` — e.g. `desc2026.xml` (or `.gz`) and optionally `supp2026.xml(.gz)`.

```bash
uv run python main.py mesh build             # finds the newest descYYYY + matching suppYYYY itself
uv run python main.py mesh info
uv run python main.py mesh match "Type II diabetes" "relapsed ALL" "NA - healthy volunteers"
uv run python main.py mesh abbreviations     # check the curated abbreviation table
```

MeSH data courtesy of the U.S. National Library of Medicine; show the attribution and MeSH version
(`mesh info`) in the product.

## Typical workflow

```bash
uv run python main.py ingest updates --cond "Alzheimer" --since 2021-01-01          # ClinicalTrials.gov
uv run python main.py ingest --registry ctis updates --cond "Alzheimer" --max 50     # CTIS
uv run python main.py sites review --country ES          # confirm uncertain site merges
uv run python main.py report sites --mesh D000544 --country ES
uv run python main.py report cities --mesh D000544 --country US --sort recruiting
uv run python main.py rank --mesh D000544 --country ES --shortlist 10            # SMAA ranking
```

## Ranking (Step 8 — SMAA)

`main.py rank` ranks the named canonical sites of the chosen countries that have experience in the
indication. No weights are fixed: SMAA samples every plausible weighting (10,000 seeded draws) and
reports how often each site lands in the shortlist you need.

| Criterion | Measure | Better |
|---|---|---|
| alignment | indication trials in the window | higher |
| volume | all trials in the window | higher |
| completion | Beta-Binomial completion record, empirical-Bayes prior fitted to the pool; **re-drawn every draw**, so thin records widen a site's rank range instead of scoring zero | higher |
| competition | recruiting indication trials in the site's city, excluding its own | lower |
| load | trials recruiting at the site now | lower |

Columns are percentiles within the candidate pool. Output per site: **P(top K)** (default ordering),
expected rank, rank acceptabilities, central weights ("favoured when …"), confidence factor,
evidence level and a plain-language explanation. Options: `--shortlist K`, `--prefer alignment>volume`
(ordinal preferences, e.g. from the expert workshop), `--years / --half-life / --all-history /
--anchor`, `--draws`, `--seed`, `--json FILE` (API contract format).

Precision: every acceptability has a standard error ≤ 1/(2√N) = ±0.005 at N = 10,000.

After any normaliser change: `main.py ingest reprocess` (and `--registry ctis reprocess`) rebuilds
everything from the stored raw payloads — no network.

## Moving an existing database

The database and MeSH index from the earlier embedded setup work unchanged: copy that `data/`
folder into this repository's `data/` (or point `[paths]` in `site_intelligence.toml` at it).

## HTTP API (Step 9)

```bash
export SITE_INTEL_API_KEYS="a-long-random-reader-key"        # comma-separated; never in the config file
export SITE_INTEL_ADMIN_KEYS="a-different-admin-key"
uv run python main.py serve                                 # http://127.0.0.1:8100 — docs at /docs
# local development without keys:  SITE_INTEL_ALLOW_ANONYMOUS=1 uv run python main.py serve
```

Requests carry `X-API-Key: <key>` or `Authorization: Bearer <key>`. All JSON is camelCase.

| Method & path | Purpose |
|---|---|
| `GET /health` | Liveness, schema and data version (no key) |
| `GET /v1/meta` | Freshness per registry, store counts, MeSH version + NLM attribution |
| `GET /v1/conditions/search?q=` | Indication typeahead → MeSH concepts with stored trial counts |
| `POST /v1/recommendations?limit=` | Ranked sites (SMAA) + their areas + run metadata. `X-Cache: HIT/MISS`, `X-Run-Id` |
| `GET /v1/recommendations/{runId}/map` | GeoJSON (RFC 7946, [lon, lat]) of that run's sites and areas |
| `POST /v1/areas?sort=competition\|activity\|recruiting` | City areas for an indication, without ranking |
| `GET /v1/trials/{ref}` | Trial detail by trial UID, NCT number or EU CT number |
| `GET /v1/sites/{siteId}` | Canonical site: merged name variants and trials (paginated) |
| `GET /v1/admin/site-review` · `POST /v1/admin/site-decisions` | Review queue (admin key) |

Errors always use the `ErrorResponse` shape (`code`, `message`, `details`). Recommendation runs are
cached by request + data version, so a repeated request is instant and any ingestion run or review
decision invalidates the cache automatically. Coordinates are registry city centroids
(`precision: CITY`); CTIS-only sites have none until the gazetteer step.

**React integration.** Generate TypeScript types from the running service (the flag matters:
it keeps request fields with defaults optional, while response fields are always present):
`npx openapi-typescript http://127.0.0.1:8100/openapi.json -o src/api/site-intelligence.d.ts --default-non-nullable false`.
Set your dev server's origin in `[api] cors_origins` (default: localhost:5173 and :3000). Keep the
API key on your backend (or a proxy) — never ship it in browser code.

## Epidemiology & prevalence (Step 10)

Multi-source disease burden staged behind the API, one block per publisher — never pooled,
never averaged, each carrying its own licence and match tier.

```
python main.py epi worklist --out crosswalk.csv --top 60   # review worklist from YOUR corpus
python main.py epi add-source --source-id WHO_GHE_2021 ...  # register the release first (FK)
python main.py epi load-map --file crosswalk.csv            # load the REVIEWED crosswalk
python main.py epi load --source-id WHO_GHE_2021 --reader who_ghe --file ghe.csv \
       --countries alpha3_alpha2.csv
python main.py epi show D000544 --country ES --country US
```

`GET /v1/epidemiology/{mesh_ui}?countries=ES&countries=US` returns the same thing as JSON.

`mesh_cause_map` **ships empty.** MeSH, WHO GHE, IHME GBD and Eurostat use disjoint cause
vocabularies, and a guessed mapping renders downstream exactly like a reviewed one. An unmapped
descriptor returns 200 with an empty `blocks` array and an explicit note — **it is not zero**.
A runnable, clearly-unreviewed demo fixture is in `data/samples/prevalence_demo/`.

**Licences differ and one of them gates deployment:** WHO GHE is CC BY-4.0, Eurostat is open
with attribution, and **IHME GBD is free for non-commercial use only** — clear it before a
pharma or CRO deployment. `prevalence_source.licence` is required and is rendered in a footnote
badge on every panel.

## Data protection

Raw registry payloads (`raw_record`) contain investigators' and contacts' names, e-mails and phone
numbers as published by the registries; canonical records and queryable tables do not. Agree a
retention policy for the raw store (GDPR / DPDP) before production. Investigator contact fields
exist in the schema but are never populated or exposed without an approved lawful basis.

# Site Intelligence — React integration (Roadmap C1–C2)

Type-checked (`tsc --strict`, no unused code), bundled (`vite build`) and run end to end against the
live API (11/11 checks: client → API → rendered components). Matches backend **v0.9.1**.

```
src/api/site-intelligence.d.ts        generated types (do not edit — regenerate)
src/api/openapi.snapshot.json         the schema they were generated from (diff it on upgrades)
src/api/siteIntelligence.ts           typed client: meta · searchConditions · recommend · runMap · areas · site · trial
src/hooks/useSiteIntelligence.ts      useRecommendations (cancels stale runs, loads the map) · useConditionSearch (debounced)
src/components/site-intelligence/
  SiteIntelligence.tsx                page: search form → run summary → grid + map → areas
  ResultsGrid.tsx                     P(top K) bar · expected rank · criterion chips · confidence · evidence
  EvidenceList.tsx                    registry links + linked registrations (NCT ↔ EU CT ↔ EudraCT)
  SiteMap.tsx                         Leaflet; GeoJSON [lon, lat] → Leaflet [lat, lon]
  AreaPanel.tsx · format.ts · site-intelligence.css
vite.config.ts                        dev proxy /si-api → API, adds the key server-side
scripts/smoke.tsx                     end-to-end check against a running API
package.additions.json                scripts and dependencies to merge into your package.json
```

## Install into your frontend

1. Copy `src/api`, `src/hooks`, `src/components/site-intelligence` and `scripts/` into your app.
2. Merge `package.additions.json` into `package.json`; `npm install`.
   React 19 → use `react-leaflet@^5` instead of `^4`.
3. Merge the `server.proxy` block of `vite.config.ts` into yours (keep your existing plugins).
4. Render the page: `import SiteIntelligence from "./components/site-intelligence/SiteIntelligence";`
   — or reuse `ResultsGrid`, `SiteMap`, `AreaPanel` inside your existing layout.

## Run

```bash
# terminal 1 — API (Site Intelligence repo)
SITE_INTEL_API_KEYS=dev-reader-key uv run python main.py serve
# terminal 2 — frontend
SITE_INTEL_API_URL=http://127.0.0.1:8100 SITE_INTEL_API_KEY=dev-reader-key npm run dev
```

The key lives only in the dev server's environment (no `VITE_` prefix → never in the bundle).
In production, your gateway or the Hakase backend forwards `/si-api/*` and adds the key.

## Keeping the contract in sync

After any API upgrade: `npm run api:types`, then `npx tsc --noEmit`. Every field the UI uses is typed
from the schema, so a renamed or removed field becomes a compile error rather than a blank cell.
`npm run api:smoke` (with the API running and `SITE_INTEL_*` set accordingly) re-checks the whole path.

## Seeing the prevalence map with data

The panel renders the unmapped note, not a map, until `mesh_cause_map` has rows — that is
the shipped state and it is deliberate. To get a map on a dev machine, stage the demo
fixture into a scratch database (the figures are placeholders, signed `DEMO_NOT_REVIEWED`):

```
cd ../hakase-site-intelligence
python main.py epi --db /tmp/demo.sqlite3 add-source \
    --source-id WHO_GHE_DEMO --source-name "WHO GHE (demo fixture)" --vintage 2021 \
    --licence "CC BY-4.0, attribution required" --url https://www.who.int/data/gho
python main.py epi --db /tmp/demo.sqlite3 load-map --file data/samples/prevalence_demo/crosswalk.csv
python main.py epi --db /tmp/demo.sqlite3 load --source-id WHO_GHE_DEMO --reader who_ghe \
    --file data/samples/prevalence_demo/who_ghe.csv \
    --countries data/samples/prevalence_demo/countries.csv
SITE_INTEL_DB=/tmp/demo.sqlite3 SITE_INTEL_ALLOW_ANONYMOUS=1 python main.py serve
```

Then search **Alzheimer Disease (D000544)** with Spain, the United States or France.

`PrevalenceMap` also takes a `devSample` prop that renders three illustrative countries
under a red SAMPLE DATA banner. It is ignored outside a dev build and is **not** a
fallback on empty data — see the comment on the prop for why an automatic one is unsafe.

## Epidemiology panel (`src/components/prevalence/`)

A twin map beneath the site map, driven by the same indication and country selection — by
props from the master bar, not a second store, so the two maps cannot disagree.

```
PrevalencePanel.tsx   source tabs, loading skeleton, unmapped state
PrevalenceMap.tsx     Leaflet choropleth; circle-marker fallback when no boundaries are supplied
PrevalenceStats.tsx   per-country table with uncertainty intervals and the licence footnote
scale.ts              quantile breaks + colour ramp — DOM-free, unit-testable
usePrevalence.ts      fetch + cache for GET /v1/epidemiology/{meshUi}
```

Three deliberate rendering rules:
- **No data is hatched, not shaded.** An absent country must not read as a low prevalence.
- **Breaks are quantiles of the observed values**, not a fixed 0–100 ramp: most prevalences are
  under 2% and a fixed ramp renders every disease but the commonest as one flat colour.
- **A NUMBER-metric source is not shaded at all.** A population headcount is not a density.

`boundaries` is an optional prop. World-boundary GeoJSON is **not** bundled — it is 250 KB–2 MB
and a licensing decision of its own (Natural Earth public domain, GADM not commercially
redistributable). Without it the map draws proportional circle markers.

## Field mapping

| UI | Contract field |
|---|---|
| P(top K) bar | `sites[].smaa.topKAcceptability` (K = `sites[].smaa.topK`) |
| Expected rank | `sites[].smaa.expectedRank` |
| Criterion chips (0–100) | `sites[].criteria[].value` × 100; tooltip: `rawValue`, `rawUnit`, `intervalLow/High`, `status` |
| "Favoured when" | largest entry of `sites[].smaa.centralWeights` |
| Confidence | `sites[].confidence` |
| Evidence links | `sites[].evidence[].url`, `…linkedRegistrations[].url` |
| Explanations | `sites[].flags` |
| Map | `GET /v1/recommendations/{runId}/map` → `features[].geometry.coordinates` = [lon, lat] |
| Areas | `areas[].summary` (competingTrials, competingRelatedTrials, sponsors, …) |
| Run line | `run.runId`, `run.timeWindowDescription`, `run.smaaDraws`, `run.meshVersion`; header `X-Cache` |

Positions are registry city centres (`precision: "CITY"`); CTIS-only sites have no point until the
gazetteer step (roadmap 9b).

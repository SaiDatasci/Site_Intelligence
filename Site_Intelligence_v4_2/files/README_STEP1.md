# Site Intelligence — Step 1: Canonical models and contracts

Drop both folders into the backend root, next to `api/` and `server.py`:

```
hakase-clinical-backend/
├── api/                          ← untouched
├── site_intelligence/            ← NEW (this step)
│   ├── __init__.py               ENGINE_VERSION, boundary rule
│   ├── models/                   pure domain layer: no I/O, no other-layer imports
│   │   ├── base.py               CanonicalModel (frozen, extra="forbid")
│   │   ├── enums.py              all controlled vocabularies
│   │   ├── identifiers.py        trial UIDs, city keys, provisional site IDs
│   │   ├── values.py             PartialDate, MissingField, GeoPoint
│   │   ├── provenance.py         Provenance
│   │   ├── source_record.py      SourceRecord (raw-text extractor output)
│   │   ├── trial_record.py       TrialRecord + StatusFacets, TrialLocation, …
│   │   └── time_window.py        TimeWindow (parameter object, never a constant)
│   └── delivery/                 depends on models only
│       ├── contracts.py          camelCase API contracts + GeoJSON
│       ├── links.py              the only place registry URLs are built
│       └── serializers.py        TrialRecord → TrialRef / TrialDetailResponse
└── tests/site_intelligence/      102 tests (incl. import-boundary + OpenAPI checks)
```

## Dependencies

* Runtime: `pydantic>=2.7` (already present via FastAPI). No new runtime dependencies.
* Tests: `pytest` (dev). `test_openapi.py` additionally uses FastAPI's TestClient and
  skips automatically if FastAPI is not importable.

```bash
uv add --dev pytest          # once
uv run pytest tests/site_intelligence -q
```

## Rules encoded in this step

| Rule | Where enforced |
|---|---|
| Package never imports legacy `api/`, `modules/`, `temp/` | `test_delivery.py::test_package_never_imports_legacy_api` |
| Missing data is a state (None/UNKNOWN + `MissingField`), never an error or a zero | `trial_record.py` docstring + defaults |
| Contradictory states (e.g. recruiting + ended) are rejected | `StatusFacets._consistent` |
| Masked / country-only / unplaceable locations can never carry a site ID or site-precision coordinates | `TrialLocation._class_invariants` |
| Site identity = organisation + address + city (same org in two cities = two sites) | `make_provisional_site_id` |
| City metrics keyed by ISO country + normalised city; "city not specified" for country-only | `make_city_key` |
| Partial dates keep their precision; time window applied at read time; future events weigh 0 | `PartialDate`, `TimeWindow` |
| No licensed vocabularies (MedDRA never extracted); MeSH canonical, ICD-11 unmodified | `SourceRecord`, `ConditionRef` |
| SMAA's K comes from the user (`shortlistSize` is required) | `RecommendRequest` |
| GeoJSON coordinates are `[lon, lat]`; areas never use SITE precision | `GeoJsonPoint`, `AreaResult`, `MapFeatureProperties` |

Nothing in the running application changes in this step: no router is registered yet.

**Next: Step 2 — MeSH loader and text-to-MeSH matching.**

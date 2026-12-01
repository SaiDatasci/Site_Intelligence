"""
Bulk loaders for the staged prevalence layer.

Deliberately file-based, not API-based. The three named sources publish bulk downloads;
IHME GBD additionally requires registration and sends no CORS headers, and WHO GHO was
returning HTTP 500 on every path when this was assessed. A scheduled file load with
last-known-good semantics is both simpler and more available than a live client.

Each ``read_*`` function maps one publisher's column names onto PrevalenceEstimate and is
the only place that knows about that publisher's layout. Add a source by adding a reader;
nothing downstream changes.
"""
from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from pathlib import Path

from .models import CauseMapping, PrevalenceEstimate, PrevalenceSource

#: ISO alpha-3 → alpha-2 for the sources that publish alpha-3 (WHO, IHME). Only the codes
#: present in the backend's own countries.csv are accepted; anything else is reported
#: rather than guessed.
def _alpha3_to_alpha2(countries_csv: Path) -> dict[str, str]:
    raise NotImplementedError(
        "Supply an explicit alpha-3 → alpha-2 table. countries.csv carries alpha-2 only, so "
        "this mapping must come from the publisher's own location file (GBD location hierarchy "
        "or the WHO DIMENSION/COUNTRY list) and be reviewed, not inferred."
    )


def read_who_ghe(path: Path, *, source_id: str, mesh_ui_by_cause: dict[str, str],
                 alpha2_by_alpha3: dict[str, str]) -> Iterator[PrevalenceEstimate]:
    """
    WHO Global Health Estimates bulk CSV.

    Expected columns: COUNTRY (alpha-3), GHE_CAUSE_CODE, YEAR, SEX, AGEGROUP, VAL,
    LOWER, UPPER — rates per 100,000. Rows whose cause has no reviewed MeSH mapping, or
    whose country is not in the alpha-2 table, are SKIPPED rather than guessed.
    """
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            mesh_ui = mesh_ui_by_cause.get((row.get("GHE_CAUSE_CODE") or "").strip())
            iso2 = alpha2_by_alpha3.get((row.get("COUNTRY") or "").strip().upper())
            if not mesh_ui or not iso2:
                continue
            value = _float(row.get("VAL"))
            if value is None:
                continue
            yield PrevalenceEstimate(
                source_id=source_id, mesh_ui=mesh_ui, country_iso=iso2,
                year=int(row["YEAR"]), sex=(row.get("SEX") or "BOTH").upper(),
                age_group=(row.get("AGEGROUP") or "ALL_AGES").upper(),
                metric="RATE_PER_100K", value=value,
                prevalence_pct=value / 1000.0,          # per 100k → percent
                lower_bound=_float(row.get("LOWER")), upper_bound=_float(row.get("UPPER")),
            )


def read_ihme_gbd(path: Path, *, source_id: str, mesh_ui_by_cause: dict[str, str],
                  alpha2_by_alpha3: dict[str, str]) -> Iterator[PrevalenceEstimate]:
    """
    IHME GBD Results export (the permanent-link CSV).

    Expected columns: location_id/location_name, cause_id, year, sex_name, age_name,
    metric_name (Rate|Percent|Number), val, lower, upper. GBD keys locations by integer
    id, so ``alpha2_by_alpha3`` must be built from the GBD location hierarchy file.
    """
    metrics = {"Percent": "PERCENT", "Rate": "RATE_PER_100K", "Number": "NUMBER"}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            mesh_ui = mesh_ui_by_cause.get((row.get("cause_id") or "").strip())
            iso2 = alpha2_by_alpha3.get((row.get("location_code") or "").strip().upper())
            metric = metrics.get((row.get("metric_name") or "").strip())
            value = _float(row.get("val"))
            if not (mesh_ui and iso2 and metric) or value is None:
                continue
            yield PrevalenceEstimate(
                source_id=source_id, mesh_ui=mesh_ui, country_iso=iso2,
                year=int(row["year"]), sex=(row.get("sex_name") or "Both").upper().replace(" ", "_"),
                age_group=(row.get("age_name") or "ALL_AGES").upper().replace(" ", "_"),
                metric=metric, value=value,
                prevalence_pct=value if metric == "PERCENT" else (value / 1000.0 if metric == "RATE_PER_100K" else None),
                lower_bound=_float(row.get("lower")), upper_bound=_float(row.get("upper")),
            )


def read_eurostat(path: Path, *, source_id: str, mesh_ui_by_cause: dict[str, str]) -> Iterator[PrevalenceEstimate]:
    """
    Eurostat health TSV/CSV export. Eurostat publishes alpha-2 already, and ICD-10
    groupings rather than a cause vocabulary, so no alpha-3 table is needed.
    Expected columns: geo, icd10, TIME_PERIOD, OBS_VALUE.
    """
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            mesh_ui = mesh_ui_by_cause.get((row.get("icd10") or "").strip())
            value = _float(row.get("OBS_VALUE"))
            iso2 = (row.get("geo") or "").strip().upper()
            if not mesh_ui or value is None or len(iso2) != 2:   # 0.0 is a datum, not a miss
                continue
            yield PrevalenceEstimate(
                source_id=source_id, mesh_ui=mesh_ui, country_iso=iso2,
                year=int(row["TIME_PERIOD"]), metric="PERCENT",
                value=value, prevalence_pct=value,
            )


def _float(raw: str | None) -> float | None:
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return None


# ── persistence ──────────────────────────────────────────────────────────────
def load_source(repo, source: PrevalenceSource) -> None:
    repo.upsert_prevalence_source(source)


def load_cause_map(repo, mappings: Iterable[CauseMapping]) -> int:
    return repo.upsert_cause_mappings(list(mappings))


def load_estimates(repo, estimates: Iterable[PrevalenceEstimate], *, batch: int = 5000) -> int:
    """
    Last-known-good: rows are upserted in batches, so a partial file leaves the previous
    load intact rather than emptying the table. Mirrors the ingestion pipeline's
    behaviour on a failed registry fetch.
    """
    total, chunk = 0, []
    for estimate in estimates:
        chunk.append(estimate)
        if len(chunk) >= batch:
            total += repo.upsert_prevalence_estimates(chunk)
            chunk = []
    if chunk:
        total += repo.upsert_prevalence_estimates(chunk)
    return total

#!/usr/bin/env python
"""
Stage DEMONSTRATION prevalence data so the Epidemiology panel renders end to end.

    python scripts/seed_prevalence.py --db /tmp/demo.sqlite3
    python scripts/seed_prevalence.py --db /tmp/demo.sqlite3 --mesh D003920 --mesh D001943
    python scripts/seed_prevalence.py --db /tmp/demo.sqlite3 --clear

THE FIGURES BELOW ARE NOT EPIDEMIOLOGY. They are shaped like WHO GHE output so the loader,
the query layer, the choropleth and the licence badge can all be exercised, and every row is
signed ``DEMO_NOT_REVIEWED`` with a cause code prefixed ``DEMO_`` so it is obvious in
``mesh_cause_map`` that no epidemiologist approved it.

The script therefore REFUSES to touch the configured production database: pass an explicit
``--db`` pointing somewhere disposable. Real data goes through
``epi seed-sources`` → ``epi worklist`` → human review → ``epi load-map`` → ``epi load``.

Metric note: values are RATE_PER_100K, which is what GHE publishes, and ``prevalence_pct`` is
derived as ``value / 1000``. That matters for the map — a NUMBER-metric source is deliberately
not shaded, so seeding headcounts would leave the choropleth blank by design.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from site_intelligence.config import load_settings                              # noqa: E402
from site_intelligence.epidemiology.loader import (                             # noqa: E402
    load_cause_map, load_estimates, load_source,
)
from site_intelligence.epidemiology.models import (                             # noqa: E402
    CauseMapping, PrevalenceEstimate, PrevalenceSource,
)
from site_intelligence.storage.database import resolve_db_path                  # noqa: E402
from site_intelligence.storage.sqlite_repository import SqliteTrialRepository   # noqa: E402

DEMO_MARK = "DEMO_NOT_REVIEWED"

SOURCES = [
    PrevalenceSource(
        source_id="WHO_GHE_DEMO", source_name="WHO GHE (demo fixture)", release_vintage="2021",
        licence="CC BY-NC-SA 3.0 IGO (WHO standard data terms) — DEMO DATA, not WHO figures",
        source_url="https://www.who.int/data/global-health-estimates",
        retrieved_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
    PrevalenceSource(
        source_id="IHME_GBD_DEMO", source_name="IHME GBD (demo fixture)", release_vintage="2021",
        licence="IHME Free-of-Charge Non-commercial User Agreement — DEMO DATA, not IHME figures",
        source_url="https://ghdx.healthdata.org/gbd-2021",
        retrieved_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
]

#: Rate per 100,000, by country. Two sources deliberately DISAGREE on the same country-year:
#: the panel shows them side by side rather than averaging, and the gap is the signal.
RATES: dict[str, dict[str, float]] = {
    "WHO_GHE_DEMO": {"US": 1340.0, "IN": 950.0, "ES": 1180.0, "DE": 1265.0, "FR": 1210.0,
                     "GB": 1150.0, "IT": 1320.0, "JP": 1480.0, "CA": 1230.0, "BR": 870.0},
    "IHME_GBD_DEMO": {"US": 1410.0, "IN": 1020.0, "ES": 1270.0, "DE": 1190.0, "FR": 1305.0,
                      "GB": 1225.0, "IT": 1395.0, "JP": 1520.0, "CA": 1180.0, "BR": 935.0},
}

#: Indications to stage. D000544 and D010300 mirror the corpus; the rest exist so a query in
#: another therapeutic area also lands on a shaded map.
DEFAULT_MESH = ["D000544", "D010300", "D003920", "D001943", "D010190"]

#: Two vintages per country so "latest year wins" is exercised, with the earlier one lower.
YEARS = {2019: 0.93, 2021: 1.00}


def seed(repo, mesh_uis: list[str], *, years: dict[int, float] = YEARS) -> tuple[int, int, int]:
    now = datetime.now(timezone.utc)
    for source in SOURCES:
        load_source(repo, source)

    mappings = [
        CauseMapping(mesh_ui=ui, source_id=source.source_id, cause_code=f"DEMO_{ui}",
                     match_tier="BROADER", decided_by=DEMO_MARK, decided_at=now)
        for ui in mesh_uis for source in SOURCES
    ]
    mapped = load_cause_map(repo, mappings)

    estimates = [
        PrevalenceEstimate(
            source_id=source_id, mesh_ui=ui, country_iso=iso, year=year,
            sex="BOTH", age_group="ALL_AGES", metric="RATE_PER_100K",
            value=round(rate * factor, 1),
            prevalence_pct=round(rate * factor / 1000.0, 4),
            lower_bound=round(rate * factor * 0.80, 1),
            upper_bound=round(rate * factor * 1.25, 1),
        )
        for source_id, by_country in RATES.items()
        for iso, rate in by_country.items()
        for ui in mesh_uis
        for year, factor in years.items()
    ]
    staged = load_estimates(repo, estimates)
    return len(SOURCES), mapped, staged


def clear(repo) -> None:
    """Remove only DEMO rows, leaving any reviewed crosswalk intact."""
    with repo._connection() as conn:                                      # noqa: SLF001
        conn.execute("DELETE FROM prevalence_estimate WHERE source_id LIKE '%_DEMO'")
        conn.execute("DELETE FROM mesh_cause_map WHERE decided_by = ?", (DEMO_MARK,))
        conn.execute("DELETE FROM prevalence_source WHERE source_id LIKE '%_DEMO'")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True, help="scratch database (NOT the production one)")
    parser.add_argument("--mesh", action="append", metavar="UI",
                        help=f"repeatable; default {' '.join(DEFAULT_MESH)}")
    parser.add_argument("--clear", action="store_true", help="remove demo rows and exit")
    parser.add_argument("--force", action="store_true",
                        help="allow writing to the configured production database")
    args = parser.parse_args(argv)

    target = Path(args.db).expanduser().resolve()
    configured = Path(resolve_db_path()).expanduser().resolve()
    if target == configured and not args.force:
        print(f"refusing to seed demo data into the configured database:\n  {configured}\n"
              f"pass a scratch path, or --force if you really mean it", file=sys.stderr)
        return 2

    repo = SqliteTrialRepository(target)
    if args.clear:
        clear(repo)
        print(f"demo rows removed from {target}")
        return 0

    mesh_uis = args.mesh or DEFAULT_MESH
    sources, mapped, staged = seed(repo, mesh_uis)
    print(f"{sources} sources · {mapped} cause mappings · {staged} estimates -> {target}")
    print(f"  indications : {', '.join(mesh_uis)}")
    print(f"  countries   : {', '.join(sorted(RATES['WHO_GHE_DEMO']))}")
    print(f"  years       : {', '.join(str(y) for y in sorted(YEARS))}  (latest wins unless ?year= is given)")
    print("\nDEMO DATA — signed DEMO_NOT_REVIEWED, cause codes prefixed DEMO_. Not WHO or IHME "
          "figures.\nServe it with:")
    print(f"  SITE_INTEL_DB={target} SITE_INTEL_ALLOW_ANONYMOUS=1 python main.py serve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

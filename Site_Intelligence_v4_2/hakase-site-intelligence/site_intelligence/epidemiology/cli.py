"""
Prevalence layer operations (run via ``main.py epi``).

    main.py epi worklist --out crosswalk.csv --top 60      crosswalk review worklist, ranked by trial volume
    main.py epi sources                                    list staged sources and their licences
    main.py epi load-map --file crosswalk.csv              load a REVIEWED crosswalk
    main.py epi load --source-id WHO_GHE_2021 --reader who_ghe --file ghe.csv \
            --source-name "WHO Global Health Estimates" --vintage 2021 \
            --licence "CC BY-4.0" --url https://www.who.int/data/gho
    main.py epi show D000544 --country ES --country US     what the API will return

The crosswalk ships EMPTY on purpose. MeSH, WHO GHE, IHME GBD and Eurostat use disjoint
cause vocabularies, and a guessed mapping is indistinguishable downstream from a reviewed
one — it would put an authoritative-looking prevalence next to a site shortlist. `worklist`
emits the descriptors that actually carry trials in this database, ranked by trial count,
with the cause-code columns blank for an epidemiologist to fill in and sign.
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from ..storage.sqlite_repository import SqliteTrialRepository
from .loader import load_cause_map, load_estimates, load_source, read_eurostat, read_ihme_gbd, read_who_ghe
from .models import CauseMapping, PrevalenceSource
from .query import prevalence_for

READERS = {"who_ghe": read_who_ghe, "ihme_gbd": read_ihme_gbd, "eurostat": read_eurostat}

#: Default registrations for the three target publishers.
#:
#: The licence strings are what gets rendered in the UI footnote badge and what a
#: deployment review reads, so they are recorded verbatim-as-known together with the
#: terms URL that can be checked. They are DEFAULTS, not gospel: publisher terms change
#: between vintages (WHO has restated its data terms more than once), so `seed-sources`
#: prints them for confirmation and every one can be overridden with --licence.
#:
#: The IHME string is the operative one for this platform — GBD is free of charge for
#: NON-COMMERCIAL use, which a pharma or CRO deployment is not.
SEED_SOURCES: dict[str, dict[str, str]] = {
    "WHO_GHE": {
        "source_name": "WHO Global Health Estimates",
        "release_vintage": "2021",
        "licence": "CC BY-NC-SA 3.0 IGO (WHO standard data terms — verify per release)",
        "source_url": "https://www.who.int/data/global-health-estimates",
    },
    "IHME_GBD": {
        "source_name": "IHME Global Burden of Disease",
        "release_vintage": "2021",
        "licence": ("IHME Free-of-Charge Non-commercial User Agreement — "
                    "NOT cleared for commercial use"),
        "source_url": "https://ghdx.healthdata.org/gbd-2021",
    },
    "EUROSTAT": {
        "source_name": "Eurostat health statistics",
        "release_vintage": "2024",
        "licence": "CC BY 4.0 (Eurostat reuse policy, attribution required)",
        "source_url": "https://ec.europa.eu/eurostat/web/health/database",
    },
}
WORKLIST_COLUMNS = ["mesh_ui", "mesh_label", "trial_count", "source_id", "cause_code",
                    "icd11_code", "match_tier", "decided_by"]


def _repo(args) -> SqliteTrialRepository:
    return SqliteTrialRepository(Path(args.db) if args.db else None)


def _worklist(args) -> int:
    repo = _repo(args)
    rows = repo.descriptor_trial_counts(limit=args.top)
    mapped = {(m.mesh_ui, m.source_id) for ui, _, _ in rows for m in repo.cause_mappings(ui)}
    out = Path(args.out)
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=WORKLIST_COLUMNS)
        writer.writeheader()
        pending = 0
        for mesh_ui, label, count in rows:
            for source_id in args.source or ["WHO_GHE", "IHME_GBD", "EUROSTAT"]:
                if (mesh_ui, source_id) in mapped:
                    continue
                pending += 1
                writer.writerow({"mesh_ui": mesh_ui, "mesh_label": label, "trial_count": count,
                                 "source_id": source_id, "cause_code": "", "icd11_code": "",
                                 "match_tier": "", "decided_by": ""})
    covered = sum(c for _, _, c in rows)
    print(f"{len(rows)} descriptors covering {covered} trial-condition rows → {out}")
    print(f"{pending} mappings await review. Fill cause_code + match_tier "
          f"(EXACT|BROADER|NARROWER|MANUAL) + decided_by, then: main.py epi load-map --file {out}")
    return 0


SOURCE_FLAGS = ("--source-id", "--source-name", "--vintage", "--licence", "--url")


def _source_from(args) -> PrevalenceSource:
    return PrevalenceSource(source_id=args.source_id, source_name=args.source_name,
                            release_vintage=args.vintage, licence=args.licence,
                            source_url=args.url, retrieved_at=datetime.now(timezone.utc))


def _add_source(args) -> int:
    load_source(_repo(args), _source_from(args))
    print(f"registered {args.source_id} ({args.licence})")
    return 0


def _seed_sources(args) -> int:
    """
    Register the three target publishers so crosswalk rows have something to point at.

    Idempotent: re-running updates the licence and URL in place rather than duplicating
    a source, which is how a licence restatement gets propagated to the UI badge.
    Registering a source does NOT imply any data or any mapping — `mesh_cause_map` stays
    empty until an epidemiologist signs it.
    """
    repo, now = _repo(args), datetime.now(timezone.utc)
    wanted = args.only or sorted(SEED_SOURCES)
    unknown = [s for s in wanted if s not in SEED_SOURCES]
    if unknown:
        print(f"unknown source(s): {', '.join(unknown)}; "
              f"choose from {', '.join(sorted(SEED_SOURCES))}", file=sys.stderr)
        return 2
    for source_id in wanted:
        spec = dict(SEED_SOURCES[source_id])
        if args.licence and len(wanted) == 1:
            spec["licence"] = args.licence
        if args.vintage and len(wanted) == 1:
            spec["release_vintage"] = args.vintage
        load_source(repo, PrevalenceSource(source_id=source_id, retrieved_at=now, **spec))
        print(f"{source_id:<10} {spec['release_vintage']:<6} {spec['licence']}")
    print("\nThese licence strings surface in the UI footnote badge and in a deployment "
          "review. Confirm them against each publisher's current terms before release.")
    return 0


def _load_map(args) -> int:
    repo, now = _repo(args), datetime.now(timezone.utc)
    mappings, skipped = [], 0
    with Path(args.file).open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if not (row.get("cause_code") or "").strip() or not (row.get("match_tier") or "").strip():
                skipped += 1                      # an unreviewed line is not a mapping
                continue
            mappings.append(CauseMapping(
                mesh_ui=row["mesh_ui"].strip(), source_id=row["source_id"].strip(),
                cause_code=row["cause_code"].strip(),
                icd11_code=(row.get("icd11_code") or "").strip() or None,
                match_tier=row["match_tier"].strip().upper(),
                decided_by=(row.get("decided_by") or "").strip() or None, decided_at=now))
    loaded = load_cause_map(repo, mappings)
    print(f"loaded {loaded} reviewed mappings; skipped {skipped} rows with no cause_code/match_tier")
    return 0


def _load(args) -> int:
    repo = _repo(args)
    mesh_ui_by_cause = {m.cause_code: m.mesh_ui
                        for m in repo.cause_mappings_for_source(args.source_id)}
    if not mesh_ui_by_cause:
        print(f"no reviewed cause mappings for {args.source_id}; run `epi add-source` then "
              f"`epi worklist` / `epi load-map` first", file=sys.stderr)
        return 2
    reader, kwargs = READERS[args.reader], {}
    if args.reader != "eurostat":
        if not args.countries:
            print("--countries (alpha-3 → alpha-2 table) is required for this reader",
                  file=sys.stderr)
            return 2
        kwargs["alpha2_by_alpha3"] = _alpha_table(Path(args.countries))
    rows = reader(Path(args.file), source_id=args.source_id,
                  mesh_ui_by_cause=mesh_ui_by_cause, **kwargs)
    print(f"{load_estimates(repo, rows)} estimates staged for {args.source_id}")
    return 0


def _alpha_table(path: Path) -> dict[str, str]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return {r["alpha3"].strip().upper(): r["alpha2"].strip().upper()
                for r in csv.DictReader(fh) if r.get("alpha3") and r.get("alpha2")}


def _sources(args) -> int:
    for source in _repo(args).prevalence_sources():
        print(f"{source.source_id:<18} {source.release_vintage:<8} {source.licence}")
    return 0


def _show(args) -> int:
    answer = prevalence_for(_repo(args), args.mesh_ui, args.country or (), year=args.year)
    for note in answer.notes:
        print(f"note: {note}")
    for block in answer.blocks:
        print(f"\n{block.source.source_id}  [{block.mapping.match_tier}  "
              f"{block.mapping.cause_code}]  {block.source.licence}")
        for e in block.estimates:
            pct = f"{e.prevalence_pct:.3f}%" if e.prevalence_pct is not None else "—"
            bounds = (f"  ({e.lower_bound:,.2f}–{e.upper_bound:,.2f})"
                      if e.lower_bound is not None and e.upper_bound is not None else "")
            print(f"  {e.country_iso}  {e.year}  {e.value:>12,.2f} {e.metric:<14} {pct}{bounds}")
    return 0 if answer.blocks else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py epi", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", help="SQLite path (default: configured database)")
    sub = parser.add_subparsers(dest="command", required=True)

    w = sub.add_parser("worklist", help="emit the crosswalk review worklist")
    w.add_argument("--out", required=True)
    w.add_argument("--top", type=int, default=60, help="descriptors by trial count (default 60)")
    w.add_argument("--source", action="append", help="repeatable; default WHO_GHE/IHME_GBD/EUROSTAT")
    w.set_defaults(func=_worklist)

    m = sub.add_parser("load-map", help="load a reviewed crosswalk CSV")
    m.add_argument("--file", required=True)
    m.set_defaults(func=_load_map)

    d = sub.add_parser("seed-sources", help="register WHO_GHE, IHME_GBD and EUROSTAT defaults")
    d.add_argument("--only", action="append", choices=sorted(SEED_SOURCES),
                   help="repeatable; default is all three")
    d.add_argument("--licence", help="override the licence string (single --only source)")
    d.add_argument("--vintage", help="override the release vintage (single --only source)")
    d.set_defaults(func=_seed_sources)

    a = sub.add_parser("add-source", help="register a publisher release (do this first)")
    for flag in SOURCE_FLAGS:
        a.add_argument(flag, required=True)
    a.set_defaults(func=_add_source)

    l = sub.add_parser("load", help="stage estimates from a downloaded source file")
    l.add_argument("--source-id", required=True)
    l.add_argument("--file", required=True)
    l.add_argument("--reader", required=True, choices=sorted(READERS))
    l.add_argument("--countries", help="CSV with alpha3,alpha2 columns (not needed for eurostat)")
    l.set_defaults(func=_load)

    sub.add_parser("sources", help="list staged sources").set_defaults(func=_sources)

    s = sub.add_parser("show", help="what the API will return for a descriptor")
    s.add_argument("mesh_ui")
    s.add_argument("--country", action="append")
    s.add_argument("--year", type=int)
    s.set_defaults(func=_show)

    args = parser.parse_args(list(argv) if argv is not None else None)
    return args.func(args)

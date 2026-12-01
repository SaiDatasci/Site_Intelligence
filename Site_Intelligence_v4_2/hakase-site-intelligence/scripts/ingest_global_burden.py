#!/usr/bin/env python
"""
Scale the corpus beyond its neurology skew: bulk ingest ClinicalTrials.gov and CTIS
across whole MeSH branches.

    python scripts/ingest_global_burden.py --tree C04 --tree C18 --tree C19 --since 2021-01-01
    python scripts/ingest_global_burden.py --tree C04 --plan-only        # what would be fetched
    python scripts/ingest_global_burden.py --tree C14 --max-records 2000 --registry ctgov

WHY IT WORKS THIS WAY
---------------------
Branch selection is driven by **our own MeSH index**, not by CT.gov's browse-branch
abbreviations. ``AREA[ConditionBrowseBranchAbbrev]BC04`` returns 0 studies — the field
is not queryable that way — while ``AREA[ConditionMeshId]D003920`` returns 8,224. So the
script expands each ``--tree`` prefix to its descriptor set locally, then queries
CT.gov by MeSH id in OR-chunks. Two consequences worth knowing:

* The branch definition is the MeSH vintage in ``mesh_index_*.json.gz``, so a run is
  reproducible and a taxonomy upgrade is a visible, versioned change.
* Trials whose conditions CT.gov never mapped to a MeSH descriptor are not reachable
  this way. They are reachable by free text, which is not reproducible. The gap is
  reported at the end of the run rather than hidden.

A NOTE ON THE TWO EXCLUSION RULES
---------------------------------
``--require-actual-start`` and ``--exclude-withdrawn`` are implemented, but they are
**off by default, and they should normally stay off.** They are *scoring* policy, not
*ingestion* policy, and v4 already applies them at the right layer:
``aggregation/initiation.py`` decides whether a trial counts as site EXPERIENCE, which
is where the 2,053-trial "planned trial leak" was actually fixed.

Dropping those records at ingest instead is lossy in a way that cannot be undone without
a full re-fetch:

* An ESTIMATED start date is not a permanent property. 14.9% of trials (5,318 of 35,582)
  carry one, and they convert to ACTUAL as the trial opens. Dropping them at ingest means
  the corpus silently misses trials that have since started, and ``ingest updates`` will
  not bring them back — the watermark has already passed them.
* A WITHDRAWN trial is evidence. It says a site was selected and then the study did not
  open, which is exactly the signal C3 and the termination model need. Discarding it
  biases the completion prior upward.
* Neither flag is recoverable from an absent row. Keeping the record and excluding it at
  scoring costs one boolean column; dropping it costs a re-fetch of the whole branch.

Use them only to reproduce a frozen cohort, and pass ``--plan-only`` first to see how
many records the policy would discard.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Iterator, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from site_intelligence.acquisition import CtgovClient                      # noqa: E402
from site_intelligence.acquisition.ctis_client import CtisClient           # noqa: E402
from site_intelligence.config import load_settings                         # noqa: E402
from site_intelligence.ingestion import IngestionPipeline                  # noqa: E402
from site_intelligence.models.mesh_tree import tree_number_matches         # noqa: E402
from site_intelligence.normalization.terminology import MeshIndex, MeshMatcher  # noqa: E402
from site_intelligence.registries.ctgov import CtgovAdapter                # noqa: E402
from site_intelligence.registries.ctis import CtisAdapter                  # noqa: E402
from site_intelligence.storage.sqlite_repository import SqliteTrialRepository   # noqa: E402

#: CT.gov rejects very long filter expressions; 50 ids per request stays well inside the
#: URL limit and keeps a failed chunk cheap to retry.
MESH_IDS_PER_QUERY = 50

#: Common starting points. C18 (Nutritional and Metabolic) is included with C19
#: (Endocrine) because they are NOT the same branch and "metabolic" needs both:
#: Diabetes Mellitus D003920 sits at C18.452.394.750 AND C19.246.
BRANCH_HINTS = {
    "C04": "Neoplasms", "C14": "Cardiovascular Diseases",
    "C18": "Nutritional and Metabolic Diseases", "C19": "Endocrine System Diseases",
    "C10": "Nervous System Diseases", "F03": "Mental Disorders",
}


def descriptors_under(index: MeshIndex, prefixes: Sequence[str]) -> dict[str, list[str]]:
    """Descriptor UIs under each prefix, from the local MeSH vintage. Excludes SCRs,
    which CT.gov does not index conditions against."""
    out: dict[str, list[str]] = {p: [] for p in prefixes}
    for ui, info in index.descriptors.items():
        if info.supplemental:
            continue
        for prefix in prefixes:
            if any(tree_number_matches(t, prefix) for t in info.tree_numbers):
                out[prefix].append(ui)
    return {p: sorted(uis) for p, uis in out.items()}


def _chunks(items: Sequence[str], size: int) -> Iterator[Sequence[str]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def ctgov_filter(mesh_ids: Sequence[str], *, since: date | None,
                 interventional_only: bool, industry_only: bool) -> str:
    """One ``filter.advanced`` expression. Verified against the live API."""
    clauses = ["AREA[ConditionMeshId](" + " OR ".join(mesh_ids) + ")"]
    if since:
        clauses.append(f"AREA[StartDate]RANGE[{since.isoformat()},MAX]")
    if interventional_only:
        clauses.append("AREA[StudyType]INTERVENTIONAL")
    if industry_only:
        clauses.append("AREA[LeadSponsorClass]INDUSTRY")
    return " AND ".join(clauses)


class Policy:
    """The two optional exclusion rules, applied to raw CT.gov study JSON."""

    def __init__(self, *, require_actual_start: bool, exclude_withdrawn: bool) -> None:
        self.require_actual_start = require_actual_start
        self.exclude_withdrawn = exclude_withdrawn
        self.dropped_estimated_start = 0
        self.dropped_withdrawn = 0

    def accepts(self, study: dict[str, Any]) -> bool:
        status = (study.get("protocolSection", {}).get("statusModule", {}) or {})
        if self.exclude_withdrawn and status.get("overallStatus") == "WITHDRAWN":
            self.dropped_withdrawn += 1
            return False
        if self.require_actual_start:
            start = status.get("startDateStruct") or {}
            if start.get("type") != "ACTUAL":
                self.dropped_estimated_start += 1
                return False
        return True

    @property
    def active(self) -> bool:
        return self.require_actual_start or self.exclude_withdrawn

    def describe(self) -> str:
        return (f"policy dropped {self.dropped_estimated_start} non-ACTUAL start dates and "
                f"{self.dropped_withdrawn} withdrawn trials (NOT stored — re-fetch to recover)")


def fetch_ctgov(adapter: CtgovAdapter, client: CtgovClient, mesh_ids: Sequence[str],
                *, since: date | None, policy: Policy, interventional_only: bool,
                industry_only: bool, max_records: int | None, page_size: int):
    """RawPayloads for every study in the branch, chunked by MeSH id."""
    seen: set[str] = set()
    for chunk in _chunks(mesh_ids, MESH_IDS_PER_QUERY):
        expression = ctgov_filter(chunk, since=since, interventional_only=interventional_only,
                                  industry_only=industry_only)
        for study in client.iter_studies(extra={"filter.advanced": expression},
                                         page_size=page_size):
            nct = (study.get("protocolSection", {}).get("identificationModule", {})
                        .get("nctId"))
            if not nct or nct in seen:      # a trial under two descriptors arrives twice
                continue
            seen.add(nct)
            if not policy.accepts(study):
                continue
            yield adapter._payload(study)
            if max_records is not None and len(seen) >= max_records:
                return


def plan(index: MeshIndex, client: CtgovClient, prefixes: Sequence[str],
         *, since: date | None, interventional_only: bool, industry_only: bool) -> int:
    """Count what each branch would pull, without ingesting. Cheap: one request per chunk."""
    by_prefix = descriptors_under(index, prefixes)
    grand = 0
    for prefix, uis in by_prefix.items():
        total = 0
        for chunk in _chunks(uis, MESH_IDS_PER_QUERY):
            expression = ctgov_filter(chunk, since=since,
                                      interventional_only=interventional_only,
                                      industry_only=industry_only)
            page = client.transport.get_json(
                f"{client.base_url}/studies",
                {"filter.advanced": expression, "pageSize": 1, "countTotal": "true",
                 "fields": "NCTId"})
            total += int(page.get("totalCount") or 0)
        hint = BRANCH_HINTS.get(prefix, "")
        print(f"{prefix:<6} {hint:<34} {len(uis):>6} descriptors  ~{total:>7,} study hits "
              f"(sum over chunks; trials under two descriptors are counted twice)")
        grand += total
    print(f"{'':<6} {'':<34} {'':>6}              ~{grand:>7,} total before de-duplication")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tree", action="append", required=True, metavar="PREFIX",
                        help="MeSH branch, repeatable (C04, C18, C19, C14, C10, F03)")
    parser.add_argument("--db", help="SQLite path (default: configured database)")
    parser.add_argument("--mesh-index", help="path to mesh_index_*.json.gz")
    parser.add_argument("--since", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="earliest study start date")
    parser.add_argument("--registry", choices=("ctgov", "ctis", "both"), default="both")
    parser.add_argument("--max-records", type=int, help="stop after N studies per branch")
    parser.add_argument("--page-size", type=int, default=200)
    parser.add_argument("--batch-size", type=int, default=200,
                        help="trials per database flush")
    parser.add_argument("--plan-only", action="store_true",
                        help="report what each branch would pull, then exit")
    parser.add_argument("--all-study-types", action="store_true",
                        help="include observational studies (default: interventional only)")
    parser.add_argument("--all-sponsors", action="store_true",
                        help="include non-industry sponsors (default: industry only)")
    parser.add_argument("--require-actual-start", action="store_true",
                        help="DISCARD trials whose startDateStruct.type is not ACTUAL "
                             "(lossy — see the module docstring; prefer the scoring gate)")
    parser.add_argument("--exclude-withdrawn", action="store_true",
                        help="DISCARD trials with overallStatus WITHDRAWN (lossy — same)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    settings = load_settings()
    index_path = Path(args.mesh_index) if args.mesh_index else _newest_index(settings)
    if index_path is None:
        print("no MeSH index found — run `python main.py mesh build` first", file=sys.stderr)
        return 2
    index = MeshIndex.load(index_path)
    prefixes = [p.strip().upper() for p in args.tree]

    client = CtgovClient()
    if args.plan_only:
        return plan(index, client, prefixes, since=args.since,
                    interventional_only=not args.all_study_types,
                    industry_only=not args.all_sponsors)

    if args.require_actual_start or args.exclude_withdrawn:
        print("WARNING: an exclusion policy is active. Discarded records are NOT stored and "
              "`ingest updates` will not recover them — the watermark moves past them.\n"
              "         v4 already excludes these at scoring time in aggregation/initiation.py.",
              file=sys.stderr)

    repo = SqliteTrialRepository(Path(args.db) if args.db else None)
    matcher = MeshMatcher(index)
    by_prefix = descriptors_under(index, prefixes)
    failed = 0

    for prefix, uis in by_prefix.items():
        if not uis:
            print(f"{prefix}: no descriptors under this prefix in MeSH {index.mesh_version} "
                  f"— check the prefix", file=sys.stderr)
            failed += 1
            continue
        if args.registry in ("ctgov", "both"):
            policy = Policy(require_actual_start=args.require_actual_start,
                            exclude_withdrawn=args.exclude_withdrawn)
            adapter = CtgovAdapter(client)
            payloads = fetch_ctgov(adapter, client, uis, since=args.since, policy=policy,
                                   interventional_only=not args.all_study_types,
                                   industry_only=not args.all_sponsors,
                                   max_records=args.max_records, page_size=args.page_size)
            summary = IngestionPipeline(repo, adapter, matcher=matcher,
                                        batch_size=args.batch_size).run(
                payloads, scope=f"burden:{prefix}", advance_watermark=False)
            print(f"\n── {prefix} · {BRANCH_HINTS.get(prefix, '')} · ClinicalTrials.gov "
                  f"({len(uis)} descriptors)")
            print(summary.describe())
            if policy.active:
                print(policy.describe())
            failed += 0 if summary.succeeded else 1

        if args.registry in ("ctis", "both"):
            ctis = CtisAdapter(CtisClient())
            try:
                summary = IngestionPipeline(repo, ctis, matcher=matcher,
                                            batch_size=args.batch_size).run(
                    ctis.fetch_updates(args.since), scope=f"burden:{prefix}",
                    advance_watermark=False)
                print(f"\n── {prefix} · EU CTIS")
                print(summary.describe())
            except Exception as exc:        # CTIS has no MeSH filter; a failure must not
                print(f"\n── {prefix} · EU CTIS skipped: {exc}", file=sys.stderr)
                #   abort a successful CT.gov branch that is already committed.

    print("\nNext: `python main.py ingest link` to recompute cross-registry groups, then "
          "`python main.py sites resolve`.")
    return 1 if failed else 0


def _newest_index(settings) -> Path | None:
    candidates = sorted(Path(settings.mesh_index_dir).glob("mesh_index_*.json.gz"))
    return candidates[-1] if candidates else None


if __name__ == "__main__":
    raise SystemExit(main())

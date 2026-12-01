"""
Ingestion CLI (run via ``main.py ingest`` in the repository root).

  files    --dir PATH                 import saved API responses (offline)
  fetch    ID [ID…]                   fetch and import specific trials (NCT… or EU CT numbers)
  nct      NCT… [NCT…]                shortcut for: --registry ctgov fetch …
  updates  [--since D] [--cond C]     fetch by condition; advances the watermark for its scope (CT.gov)
  show     TRIAL_UID|NCT…|EU CT no.   print a stored trial and its other registrations
  reprocess                           re-normalise stored raw payloads (after a normaliser update; no network)
  link                                recompute cross-registry groups
  issues   [--run RUN_ID]             data-quality issue counts

Global: --registry ctgov|ctis (default ctgov), --db PATH
Ingest options: --mesh-index PATH | --no-mesh, --transport auto|urllib|curl
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from ..acquisition.ctgov_client import CtgovClient
from ..acquisition.ctis_client import CtisClient
from ..acquisition.transport import AutoTransport, TransportError, make_transport
from ..delivery.serializers import to_trial_detail
from ..models.enums import Registry
from ..models.identifiers import EU_CT_PATTERN, IdentifierError, is_valid_trial_uid, make_trial_uid
from ..normalization.terminology.matcher import MeshMatcher
from ..normalization.terminology.mesh_index import MeshIndex, MeshIndexError
from ..registries.base import RegistryAdapter
from ..registries.ctgov.adapter import CtgovAdapter
from ..registries.ctis.adapter import CtisAdapter
from ..storage.database import MigrationError
from ..storage.sqlite_repository import SqliteTrialRepository
from .pipeline import IngestionPipeline


def _mesh_dir() -> Path:
    from ..config import load_settings

    return load_settings().mesh_index_dir
EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


def _matcher(args: argparse.Namespace) -> MeshMatcher | None:
    if args.no_mesh:
        print("MeSH matching disabled (--no-mesh): text conditions stored unmapped", file=sys.stderr)
        return None
    path = Path(args.mesh_index) if args.mesh_index else None
    if path is None:
        candidates = sorted(_mesh_dir().glob("mesh_index_*.json.gz"))
        if not candidates:
            raise MeshIndexError("no MeSH index found — run `main.py mesh build`, or pass --no-mesh")
        path = candidates[-1]
    index = MeshIndex.load(path)
    supplementary = sum(1 for info in index.descriptors.values() if info.supplemental)
    print(f"MeSH {index.mesh_version} index loaded ({len(index.descriptors) - supplementary:,} descriptors, "
          f"{supplementary:,} supplementary concepts)", file=sys.stderr)
    return MeshMatcher(index)


def _adapter(registry: str, transport_kind: str | None) -> RegistryAdapter:
    if transport_kind is None:
        from ..config import load_settings

        transport_kind = load_settings().transport
    transport = make_transport(transport_kind)
    if registry == "ctis":
        return CtisAdapter(CtisClient(transport))
    return CtgovAdapter(CtgovClient(transport))


def _pipeline(args: argparse.Namespace) -> tuple[SqliteTrialRepository, RegistryAdapter, IngestionPipeline]:
    repo = SqliteTrialRepository(args.db)
    adapter = _adapter(args.registry, args.transport)
    progress = (lambda n: print(f"  … {n:,} records", file=sys.stderr))  # noqa: E731
    return repo, adapter, IngestionPipeline(repo, adapter, matcher=_matcher(args),
                                            batch_size=args.batch_size, progress=progress)


def _scope(args: argparse.Namespace) -> str:
    parts = [f"cond={args.cond.strip().casefold()}" if args.cond else "",
             f"term={args.term.strip().casefold()}" if args.term else ""]
    return ";".join(p for p in parts if p)


def _finish(summary, adapter: RegistryAdapter | None = None) -> int:
    print(summary.describe())
    transport = getattr(getattr(adapter, "client", None), "transport", None)
    if isinstance(transport, AutoTransport):
        used = "curl (fallback after HTTP 403)" if transport.using_fallback else "urllib"
        print(f"  transport: {used}", file=sys.stderr)
    return EXIT_OK if summary.succeeded else EXIT_FAILED


# ── commands ───────────────────────────────────────────────────────────────
def cmd_files(args: argparse.Namespace) -> int:
    _, adapter, pipeline = _pipeline(args)
    return _finish(pipeline.run(adapter.from_files(args.dir), scope="file_import"))


def cmd_fetch(args: argparse.Namespace) -> int:
    _, adapter, pipeline = _pipeline(args)
    payloads = (adapter.fetch_one(registry_id) for registry_id in args.ids)
    return _finish(pipeline.run(payloads, scope="id_list"), adapter)


def cmd_nct(args: argparse.Namespace) -> int:
    args.registry, args.ids = "ctgov", args.nct_ids
    return cmd_fetch(args)


def cmd_updates(args: argparse.Namespace) -> int:
    repo, adapter, pipeline = _pipeline(args)
    scope = _scope(args)
    since: date | None = date.fromisoformat(args.since) if args.since else None
    if since is None:
        watermark = repo.last_watermark(adapter.registry, scope)
        if watermark:
            since = date.fromisoformat(watermark[:10])
        elif not args.all_history and args.registry != "ctis":
            print(f"No watermark yet for scope {scope or '(whole registry)'!r}. Pass --since YYYY-MM-DD "
                  "or --all-history (a full backfill can be very large).", file=sys.stderr)
            return EXIT_USAGE
    if args.registry == "ctis":
        if not args.cond:
            print("CTIS updates need --cond (CTIS has no update filter; a full crawl is not supported).",
                  file=sys.stderr)
            return EXIT_USAGE
        print("Note: CTIS has no update-date filter; every matching trial is retrieved and unchanged "
              "trials are skipped by content hash.", file=sys.stderr)
    registry_name = "CTIS" if args.registry == "ctis" else "ClinicalTrials.gov"
    print(f"Fetching {registry_name} updates since {since or 'the beginning'} "
          f"for scope {scope or '(whole registry)'}", file=sys.stderr)
    payloads = adapter.fetch_updates(since, condition=args.cond, term=args.term,
                                     page_size=args.page_size, max_records=args.max)
    # a capped run (--max) is incomplete, so it must not move the watermark
    return _finish(pipeline.run(payloads, scope=scope, advance_watermark=args.max is None), adapter)


def cmd_show(args: argparse.Namespace) -> int:
    repo = SqliteTrialRepository(args.db)
    ref = args.trial.strip()
    if is_valid_trial_uid(ref):
        uid = ref
    elif EU_CT_PATTERN.match(ref):
        uid = make_trial_uid(Registry.CTIS, ref)
    else:
        uid = make_trial_uid(Registry.CTGOV, ref)
    trial = repo.get_trial(uid)
    if trial is None:
        print(f"{uid} is not in the store", file=sys.stderr)
        return EXIT_FAILED
    print(json.dumps(to_trial_detail(trial).model_dump(mode="json", by_alias=True), indent=2, ensure_ascii=False))
    group = repo.canonical_group(uid)
    if len(group) > 1:
        print(f"same trial, also registered as: {', '.join(g for g in group if g != uid)}", file=sys.stderr)
    return EXIT_OK


def cmd_reprocess(args: argparse.Namespace) -> int:
    repo, adapter, pipeline = _pipeline(args)
    return _finish(pipeline.run(repo.iter_latest_raw(adapter.registry), scope="reprocess"))


def cmd_link(args: argparse.Namespace) -> int:
    result = SqliteTrialRepository(args.db).assign_canonical_ids()
    print(f"{result.trials:,} registrations → {result.groups:,} trials; "
          f"{result.multi_registry_groups:,} registered in more than one registry; "
          f"{result.changed:,} canonical IDs updated")
    for conflict in result.conflicts:
        print(f"  refused: {conflict}")
    return EXIT_OK


def cmd_issues(args: argparse.Namespace) -> int:
    repo = SqliteTrialRepository(args.db)
    if args.all:
        run_id, label = None, "all runs"
    elif args.run:
        matches = [r for r in repo.recent_runs(1000) if r.run_id.startswith(args.run)]
        if len(matches) != 1:
            print(f"run {args.run!r} matches {len(matches)} runs", file=sys.stderr)
            return EXIT_USAGE
        run_id, label = matches[0].run_id, f"run {matches[0].run_id[:8]} ({matches[0].registry})"
    else:
        latest = repo.recent_runs(1)
        if not latest:
            print("no runs recorded")
            return EXIT_OK
        run_id, label = latest[0].run_id, f"latest run {latest[0].run_id[:8]} ({latest[0].registry})"
    counts = repo.issue_counts(run_id)
    print(f"issues — {label}  (use --all for every run, --run ID for one)")
    if not counts:
        print("no issues recorded")
    for issue_type, n in counts.items():
        print(f"{issue_type:<26} {n:>8,}")
    return EXIT_OK


# ── parser ─────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py ingest", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", help="database path (default: $SITE_INTEL_DB or data/site_intelligence.sqlite3)")
    parser.add_argument("--registry", choices=("ctgov", "ctis"), default="ctgov",
                        help="registry for files / fetch / updates (default: ctgov)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    def ingest_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--mesh-index", help="MeSH index (default: latest in data/terminology/)")
        p.add_argument("--no-mesh", action="store_true", help="skip MeSH matching of condition text")
        p.add_argument("--transport", choices=("auto", "urllib", "curl"),
                       help="network transport (default: config [ingestion] transport, else auto)")
        p.add_argument("--batch-size", type=int, default=200)

    p = sub.add_parser("files", help="import saved API responses")
    p.add_argument("--dir", required=True)
    ingest_options(p)
    p.set_defaults(func=cmd_files)

    p = sub.add_parser("fetch", help="fetch and import specific trials (NCT… or EU CT numbers)")
    p.add_argument("ids", nargs="+")
    ingest_options(p)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("nct", help="shortcut: fetch ClinicalTrials.gov trials")
    p.add_argument("nct_ids", nargs="+")
    ingest_options(p)
    p.set_defaults(func=cmd_nct)

    p = sub.add_parser("updates", help="incremental fetch since the scope's watermark")
    p.add_argument("--since", help="YYYY-MM-DD (overrides the stored watermark)")
    p.add_argument("--cond", help="limit to a condition (query.cond); defines the scope")
    p.add_argument("--term", help="free-text filter (query.term); defines the scope")
    p.add_argument("--max", type=int, help="stop after N records (test runs; watermark not advanced)")
    p.add_argument("--page-size", type=int, default=200)
    p.add_argument("--all-history", action="store_true", help="allow a first run without --since")
    ingest_options(p)
    p.set_defaults(func=cmd_updates)

    p = sub.add_parser("show", help="print a stored trial")
    p.add_argument("trial", help="trial UID (CTGOV:NCT…) or NCT number")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("reprocess", help="re-normalise stored raw payloads (no network)")
    ingest_options(p)
    p.set_defaults(func=cmd_reprocess)

    p = sub.add_parser("link", help="recompute cross-registry groups")
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("issues", help="data-quality issue counts")
    p.add_argument("--run", help="one run (ID or its first 8 characters, as printed by ingestion)")
    p.add_argument("--all", action="store_true", help="every run (the issue log is historical)")
    p.set_defaults(func=cmd_issues)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    try:
        return args.func(args)
    except BrokenPipeError:  # output piped into `head` etc.
        sys.stderr.close()
        return EXIT_OK
    except (MeshIndexError, MigrationError, TransportError, IdentifierError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

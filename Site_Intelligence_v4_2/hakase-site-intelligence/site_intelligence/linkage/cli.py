"""
Site entity resolution CLI (run via ``main.py sites`` in the repository root).

  resolve                         re-run resolution now (also runs after every ingestion)
  review   [--country ES] [--city ES|barcelona]   pairs waiting for a human decision
  approve  SITE_A SITE_B [--note]  merge two site records (stored by name, survives reprocessing)
  reject   SITE_A SITE_B [--note]  keep two records apart (also undoes an automatic institute link)
  show     SITE_ID                 the canonical site and every record merged into it
  merged   [--country ES]          canonical sites with the most merged records (with IDs for `show`)
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from collections.abc import Sequence

from ..storage.database import MigrationError
from ..storage.sqlite_repository import SqliteTrialRepository
from .site_resolution import resolve_and_store


def _repo(args: argparse.Namespace) -> SqliteTrialRepository:
    return SqliteTrialRepository(args.db, migrate_on_open=False)


def _print_outcome(outcome) -> None:
    from ..models.enums import SiteResolution as R
    print(f"{len(outcome.canonical):,} site records → {outcome.canonical_count:,} canonical sites · "
          f"{outcome.count(R.AUTO_NAME):,} name merges · {outcome.count(R.AUTO_INSTITUTE):,} institute links · "
          f"{outcome.count(R.MANUAL):,} manual · {len(outcome.candidates):,} pairs to review")


def cmd_resolve(args: argparse.Namespace) -> int:
    _print_outcome(resolve_and_store(_repo(args)))
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    repo = _repo(args)
    candidates = repo.site_candidates(city_key=args.city, country_iso=args.country)
    if not candidates:
        print("nothing to review")
        return 0
    rows = {r.site_id: r for r in repo.site_rows([s for c in candidates for s in (c.site_a, c.site_b)])}
    # most impactful first: a decision on Hospital Clínic (38 links) matters more than on a 1-link pair
    candidates = sorted(candidates, key=lambda c: -(rows[c.site_a].links + rows[c.site_b].links))
    candidates = [c for c in candidates if rows[c.site_a].links + rows[c.site_b].links >= args.min_links]
    print(f"{len(candidates)} pair(s) to review, most trial links first\n")
    for i, c in enumerate(candidates[: args.limit], 1):
        a, b = rows[c.site_a], rows[c.site_b]
        print(f"{i:>3}. {c.city_key}  — {c.reason}")
        print(f"       A {a.site_id}  {a.display_name}  ({a.links} links)")
        print(f"       B {b.site_id}  {b.display_name}  ({b.links} links)")
    if len(candidates) > args.limit:
        print(f"… {len(candidates) - args.limit} more (use --limit)")
    print("\napprove:  python main.py sites approve SITE_A SITE_B\n"
          "reject:   python main.py sites reject SITE_A SITE_B")
    return 0


def _decide(args: argparse.Namespace, decision: str) -> int:
    repo = _repo(args)
    rows = {r.site_id: r for r in repo.site_rows([args.site_a, args.site_b])}
    missing = [s for s in (args.site_a, args.site_b) if s not in rows]
    if missing:
        print(f"unknown site(s): {', '.join(missing)}", file=sys.stderr)
        return 2
    a, b = rows[args.site_a], rows[args.site_b]
    if a.city_key != b.city_key:
        print(f"sites are in different cities ({a.city_key} vs {b.city_key}); only same-city merges are allowed",
              file=sys.stderr)
        return 2
    repo.record_site_decision(a.city_key, a.name_key, b.name_key, decision, args.note,
                              name_a=a.display_name, name_b=b.display_name)
    outcome = resolve_and_store(repo)
    same = outcome.canonical[a.site_id] == outcome.canonical[b.site_id]
    verb = "approved" if decision == "APPROVE" else "rejected"
    print(f"{verb}: {a.display_name!r} {'=' if same else '≠'} {b.display_name!r}")
    if decision == "REJECT" and same:
        print("note: still joined through other records — run `show` and reject the linking pair", file=sys.stderr)
    _print_outcome(outcome)
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    return _decide(args, "APPROVE")


def cmd_reject(args: argparse.Namespace) -> int:
    return _decide(args, "REJECT")


def cmd_show(args: argparse.Namespace) -> int:
    repo = _repo(args)
    target = next(iter(repo.site_rows([args.site_id])), None)
    if target is None:
        print(f"unknown site {args.site_id}", file=sys.stderr)
        return 2
    canonical = target.canonical_site_id or target.site_id
    members = [r for r in repo.site_rows() if (r.canonical_site_id or r.site_id) == canonical]
    print(f"canonical site {canonical} · {target.city_key} · {len(members)} record(s), "
          f"{sum(m.links for m in members)} location links")
    for m in sorted(members, key=lambda m: -m.links):
        print(f"  {m.resolution or '—':<15} {m.site_id}  {m.links:>4} links  {m.display_name}")
    return 0


def cmd_merged(args: argparse.Namespace) -> int:
    groups: dict[str, list] = defaultdict(list)
    for row in _repo(args).site_rows():
        if args.country and row.country_iso != args.country.upper():
            continue
        groups[row.canonical_site_id or row.site_id].append(row)
    ranked = sorted(groups.values(), key=lambda m: (-len(m), -sum(r.links for r in m)))
    for members in ranked[: args.limit]:
        head = next((m for m in members if m.resolution == "SELF"), members[0])
        links = sum(m.links for m in members)
        site_id = head.canonical_site_id or head.site_id
        print(f"{len(members):>3} records  {links:>5} links  {site_id}  {head.city_key:<24} {head.display_name}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py sites", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", help="database path (default: $SITE_INTEL_DB or data/site_intelligence.sqlite3)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("resolve").set_defaults(func=cmd_resolve)
    p = sub.add_parser("review")
    p.add_argument("--country")
    p.add_argument("--city", help='city key, e.g. "ES|barcelona"')
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--min-links", type=int, default=0, help="only pairs with at least this many links together")
    p.set_defaults(func=cmd_review)
    for name, func in (("approve", cmd_approve), ("reject", cmd_reject)):
        p = sub.add_parser(name)
        p.add_argument("site_a")
        p.add_argument("site_b")
        p.add_argument("--note")
        p.set_defaults(func=func)
    p = sub.add_parser("show")
    p.add_argument("site_id")
    p.set_defaults(func=cmd_show)
    p = sub.add_parser("merged")
    p.add_argument("--country")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_merged)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        sys.stderr.close()
        return 0
    except (MigrationError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

"""
Aggregation reports (run via ``main.py report`` in the repository root).

  sites   ranked named sites      cities   ranked city areas      summary   scope overview

Scope:      --country ES --country FR      (ISO alpha-2, repeatable; default: everything)
Indication: --mesh D000544                 (MeSH UI; descendants match; needs the MeSH index)
            --tree C10.228.140.380         (MeSH tree number; no index needed)
Window:     --years 5 (default) | --half-life 3 | --all-history ; --anchor YYYY-MM-DD ;
            --basis start | overlap | completion | updated
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from ..models.enums import TimeBasis, TimeWindowMode
from ..models.time_window import TimeWindow
from ..normalization.terminology.mesh_index import MeshIndex, MeshIndexError
from ..storage.database import MigrationError
from ..storage.sqlite_repository import SqliteTrialRepository
from .service import AggregationRequest, AggregationResult, Aggregator


def _mesh_dir() -> Path:
    from ..config import load_settings

    return load_settings().mesh_index_dir
_BASES = {"start": TimeBasis.START_DATE, "overlap": TimeBasis.ACTIVE_OVERLAP,
          "completion": TimeBasis.PRIMARY_COMPLETION, "updated": TimeBasis.LAST_UPDATE}


def _window(args: argparse.Namespace) -> TimeWindow:
    anchor = {"anchor_date": date.fromisoformat(args.anchor)} if args.anchor else {}
    basis = _BASES[args.basis]
    if args.all_history:
        return TimeWindow(mode=TimeWindowMode.NONE, basis=basis, **anchor)
    if args.half_life:
        return TimeWindow(mode=TimeWindowMode.DECAY, half_life_years=args.half_life,
                          length_years=args.years, basis=basis, **anchor)
    return TimeWindow(mode=TimeWindowMode.HARD, length_years=args.years or 5.0, basis=basis, **anchor)


def _indication(args: argparse.Namespace) -> tuple[tuple[str, ...], frozenset[str], str]:
    trees, uis, labels = list(args.tree or []), set(), []
    if args.mesh:
        candidates = sorted(_mesh_dir().glob("mesh_index_*.json.gz"))
        path = Path(args.mesh_index) if args.mesh_index else (candidates[-1] if candidates else None)
        if path is None:
            raise MeshIndexError("--mesh needs the MeSH index (run `main.py mesh build`) — or use --tree")
        index = MeshIndex.load(path)
        for ui in args.mesh:
            info = index.info(ui.strip())
            if info is None:
                raise MeshIndexError(f"{ui} is not in MeSH {index.mesh_version}")
            uis.add(ui.strip())
            trees += [] if info.supplemental else list(info.tree_numbers)  # SCRs match by UI only
            labels.append(f"{info.name} ({ui})")
    labels += [f"tree {t}" for t in args.tree or []]
    return tuple(dict.fromkeys(trees)), frozenset(uis), "; ".join(labels)


def _build(args: argparse.Namespace) -> tuple[AggregationResult, str]:
    trees, uis, label = _indication(args)
    request = AggregationRequest(countries=tuple(c.upper() for c in args.country or ()), window=_window(args),
                                 tree_prefixes=trees, mesh_uis=uis, exclude_non_disease=args.exclude_non_disease)
    result = Aggregator(SqliteTrialRepository(args.db, migrate_on_open=False)).build(request)
    header = result.describe() + (f"\nindication: {label}" if label else "")
    if not result.snapshot_is_current:
        header += "\nnote: 'recruiting now' is today's registry status, not the status at the anchor date"
    return result, header


def _fmt(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".") if value else "0"


def cmd_sites(args: argparse.Namespace) -> int:
    result, header = _build(args)
    print(header)
    key = {"volume": lambda s: (s.volume, s.aligned_volume),
           "aligned": lambda s: (s.aligned_volume, s.volume),
           "recruiting": lambda s: (s.aligned_recruiting_now if result.request.has_indication else s.recruiting_now,
                                    s.volume)}[args.sort]
    rows = sorted(result.sites.values(), key=key, reverse=True)[: args.limit]
    print(f"\n{'#':>3}  {'site':<46} {'city':<22} {'vol':>5} {'align':>5} {'rec':>4} "
          f"{'done':>5} {'term*':>5} {'term':>5} {'var':>3}  registries")
    for i, s in enumerate(rows, 1):
        indication = result.request.has_indication
        rec = f"{s.aligned_recruiting_now}/{s.recruiting_now}" if indication else str(s.recruiting_now)
        print(f"{i:>3}  {s.name[:46]:<46} {s.city_key[:22]:<22} {_fmt(s.volume):>5} {_fmt(s.aligned_volume):>5} "
              f"{rec:>4} {_fmt(s.completed):>5} {_fmt(s.attributable_terminations):>5} "
              f"{_fmt(s.non_attributable_terminations):>5} {len(s.variants):>3}  {','.join(sorted(s.registries))}")
    print("\nvol = trials in window · align = indication trials · rec = recruiting now"
          + (" (indication/all)" if result.request.has_indication else "")
          + " · done = completed · term* = terminations attributable to the site · term = not attributable"
          + " · var = site records merged into this site")
    return 0


def cmd_cities(args: argparse.Namespace) -> int:
    result, header = _build(args)
    print(header)
    key = {"volume": lambda c: (c.volume, c.aligned_volume),
           "aligned": lambda c: (c.aligned_volume, c.volume),
           "recruiting": lambda c: (c.competing_now if result.request.has_indication else c.recruiting_now,
                                    c.volume)}[args.sort]
    rows = sorted(result.cities.values(), key=key, reverse=True)[: args.limit]
    print(f"\n{'#':>3}  {'city':<28} {'vol':>5} {'align':>5} {'rec':>4} {'comp':>4} {'sites':>5} {'masked':>6}  "
          f"top sponsors")
    for i, c in enumerate(rows, 1):
        sponsors = sorted(c.sponsors.values(), key=lambda p: -p.volume)[:3]
        top = ", ".join(f"{(p.name or p.key)[:22]} ({_fmt(p.volume)})" for p in sponsors)
        print(f"{i:>3}  {c.city_key[:28]:<28} {_fmt(c.volume):>5} {_fmt(c.aligned_volume):>5} "
              f"{c.recruiting_now:>4} {c.competing_now:>4} {c.named_site_count:>5} {c.masked_location_count:>6}  {top}")
    print("\nvol = trials in window · align = indication trials · rec = recruiting now · "
          "comp = recruiting indication trials (competition) · masked = sponsor-masked locations")
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    result, header = _build(args)
    print(header)
    in_window = sum(1 for t in result.trials.values() if t.weight(result.request.window) > 0)
    recruiting = sum(1 for t in result.trials.values() if t.recruiting_now == "YES")
    print(f"\ntrials in window: {in_window:,} · recruiting now: {recruiting:,} · "
          f"non-disease (healthy volunteer / BE): {sum(t.non_disease for t in result.trials.values()):,}")
    if result.request.has_indication:
        aligned = [t for t in result.trials.values() if t.matches(result.request.tree_prefixes,
                                                                 result.request.mesh_uis)]
        print(f"indication trials: {len(aligned):,} "
              f"(in window {sum(1 for t in aligned if t.weight(result.request.window) > 0):,}, "
              f"recruiting {sum(1 for t in aligned if t.recruiting_now == 'YES'):,})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py report", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", help="database path (default: $SITE_INTEL_DB or data/site_intelligence.sqlite3)")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func in (("sites", cmd_sites), ("cities", cmd_cities), ("summary", cmd_summary)):
        p = sub.add_parser(name)
        p.add_argument("--country", action="append", help="ISO alpha-2 country (repeatable)")
        p.add_argument("--mesh", action="append", help="MeSH UI, e.g. D000544 (repeatable)")
        p.add_argument("--tree", action="append", help="MeSH tree number, e.g. C10.228.140.380 (repeatable)")
        p.add_argument("--mesh-index", help="MeSH index (default: latest in data/terminology/)")
        p.add_argument("--years", type=float, default=5.0, help="window length in years (default 5)")
        p.add_argument("--half-life", type=float, help="decay window with this half-life (years)")
        p.add_argument("--all-history", action="store_true", help="no time window")
        p.add_argument("--anchor", help="window anchor date YYYY-MM-DD (default: today)")
        p.add_argument("--basis", choices=sorted(_BASES), default="start")
        p.add_argument("--exclude-non-disease", action="store_true", help="drop healthy-volunteer / BE trials")
        p.add_argument("--limit", type=int, default=20)
        p.add_argument("--sort", choices=("volume", "aligned", "recruiting"), default="aligned")
        p.set_defaults(func=func)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        sys.stderr.close()
        return 0
    except (MeshIndexError, MigrationError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

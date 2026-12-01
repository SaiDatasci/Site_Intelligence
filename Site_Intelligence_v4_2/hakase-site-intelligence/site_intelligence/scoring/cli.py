"""
Site ranking (run via ``main.py rank``).

    main.py rank --mesh D000544 --country ES                       Alzheimer disease, Spain, shortlist of 10
    main.py rank --mesh D000544 --country US --shortlist 20 --show 30
    main.py rank --mesh D000544 --country ES --prefer alignment>volume --prefer completion>load
    main.py rank --tree C04 --country FR --half-life 3 --json ranking.json

Criteria: alignment · volume · completion · competition · load  (no fixed weights — SMAA samples them).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from ..aggregation.cli import _indication
from ..models.enums import CriterionId, TimeBasis, TimeWindowMode
from ..models.time_window import TimeWindow
from ..normalization.terminology.mesh_index import MeshIndexError
from ..storage.database import MigrationError
from ..storage.sqlite_repository import SqliteTrialRepository
from .contracts import to_site_results
from .criteria import LABELS
from .ranker import RankRequest, rank_sites
from .smaa import DEFAULT_DRAWS, DEFAULT_SEED, SmaaError

_BY_LABEL = {label: criterion for criterion, label in LABELS.items()}
_BASES = {"start": TimeBasis.START_DATE, "overlap": TimeBasis.ACTIVE_OVERLAP,
          "completion": TimeBasis.PRIMARY_COMPLETION, "updated": TimeBasis.LAST_UPDATE}


def _preferences(values: Sequence[str] | None) -> tuple[tuple[CriterionId, CriterionId], ...]:
    out = []
    for value in values or ():
        left, sep, right = value.partition(">")
        if not sep or left.strip() not in _BY_LABEL or right.strip() not in _BY_LABEL:
            raise ValueError(f"--prefer {value!r}: use e.g. alignment>volume with criteria "
                             f"{', '.join(_BY_LABEL)}")
        out.append((_BY_LABEL[left.strip()], _BY_LABEL[right.strip()]))
    return tuple(out)


def _window(args: argparse.Namespace) -> TimeWindow:
    anchor = {"anchor_date": date.fromisoformat(args.anchor)} if args.anchor else {}
    basis = _BASES[args.basis]
    if args.all_history:
        return TimeWindow(mode=TimeWindowMode.NONE, basis=basis, **anchor)
    if args.half_life:
        return TimeWindow(mode=TimeWindowMode.DECAY, half_life_years=args.half_life, length_years=args.years,
                          basis=basis, **anchor)
    return TimeWindow(mode=TimeWindowMode.HARD, length_years=args.years, basis=basis, **anchor)


def _pct(value: float) -> str:
    return f"{value * 100:3.0f}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py rank", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db")
    parser.add_argument("--country", action="append", help="ISO alpha-2 (repeatable)")
    parser.add_argument("--mesh", action="append", help="MeSH UI of the indication, e.g. D000544")
    parser.add_argument("--tree", action="append", help="MeSH tree number of the indication")
    parser.add_argument("--mesh-index")
    parser.add_argument("--shortlist", type=int, default=10, help="K: size of the shortlist you need (default 10)")
    parser.add_argument("--show", type=int, help="rows to print (default: the shortlist size)")
    parser.add_argument("--prefer", action="append", help="ordinal weight preference, e.g. alignment>volume")
    parser.add_argument("--min-aligned", type=int, default=1, help="minimum indication trials in window (default 1)")
    parser.add_argument("--draws", type=int, default=DEFAULT_DRAWS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--years", type=float, default=5.0)
    parser.add_argument("--half-life", type=float)
    parser.add_argument("--all-history", action="store_true")
    parser.add_argument("--anchor", help="YYYY-MM-DD")
    parser.add_argument("--basis", choices=sorted(_BASES), default="start")
    parser.add_argument("--exclude-non-disease", action="store_true")
    parser.add_argument("--json", help="also write the ranking (API contract format) to this file")
    args = parser.parse_args(argv)
    try:
        trees, uis, label = _indication(args)
        request = RankRequest(
            countries=tuple(c.upper() for c in args.country or ()), window=_window(args),
            tree_prefixes=trees, mesh_uis=uis, shortlist_size=args.shortlist,
            preferences=_preferences(args.prefer), min_aligned=args.min_aligned, draws=args.draws,
            seed=args.seed, exclude_non_disease=args.exclude_non_disease)
        result = rank_sites(SqliteTrialRepository(args.db, migrate_on_open=False), request)
    except (MeshIndexError, MigrationError, SmaaError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0

    print(result.aggregation.describe())
    if label:
        print(f"indication: {label}")
    print(result.describe())
    for note in result.notes:
        print(f"note: {note}")
    if not result.sites:
        return 1

    cols = [LABELS[c][:5] for c in result.criteria]
    k = result.smaa.top_k
    print(f"\n{'#':>3}  {'site':<40} {'city':<20} {'P(top' + str(k) + ')':>8} {'E[rank]':>7}  "
          + " ".join(f"{c:>5}" for c in cols) + "  conf    favoured when")
    for ranked in result.sites[: args.show or args.shortlist]:
        favoured = max(ranked.central_weights, key=ranked.central_weights.get) if ranked.central_weights else None
        print(f"{ranked.position:>3}  {ranked.site.name[:40]:<40} {ranked.site.city_key[:20]:<20} "
              f"{ranked.top_k_acceptability:>8.1%} {ranked.expected_rank:>7.1f}  "
              + " ".join(f"{_pct(ranked.scores[c].percentile):>5}" for c in result.criteria)
              + f"  {ranked.confidence.value:<6}  {LABELS[favoured] if favoured else '—'}")
    print(f"\nP(top{k}) = share of {result.smaa.draws:,} weight draws placing the site in the top {k} · "
          "criteria columns are percentiles within the candidate pool (100 = best; for competition and load, "
          "100 = least) · favoured when = the criterion its winning weights emphasise")
    if args.json:
        payload = {"summary": result.describe(), "notes": result.notes,
                   "sites": [s.model_dump(mode="json", by_alias=True)
                             for s in to_site_results(result, args.show or args.shortlist)]}
        Path(args.json).write_text(json.dumps(payload, indent=2, ensure_ascii=False))
        print(f"written: {args.json}")
    return 0

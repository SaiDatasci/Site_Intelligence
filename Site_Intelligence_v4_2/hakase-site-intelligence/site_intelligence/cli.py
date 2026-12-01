"""
Hakase Site Intelligence — single command-line entry point.

    python main.py <group> <command> [options]        (or, after install: site-intel <group> …)

Groups
  mesh     MeSH index: build · info · match · match-file · validate · abbreviations
  ingest   registry ingestion: files · fetch · nct · updates · reprocess · show · link · issues
  sites    site entity resolution: merged · review · approve · reject · show · resolve
  report   aggregation reports: summary · sites · cities
  rank     SMAA site ranking for an indication (Step 8)
  epi      prevalence layer: worklist · load-map · load · sources · show
  serve    run the HTTP API (Step 9) — docs at http://127.0.0.1:8100/docs
  db       database: init · status · check
  config   show the effective configuration

Run `python main.py <group> --help` for a group's commands.
"""
from __future__ import annotations

import sys
from collections.abc import Callable, Sequence

from . import ENGINE_VERSION


def _groups() -> dict[str, Callable[[Sequence[str]], int]]:
    from .aggregation.cli import main as report
    from .api.server import main as serve
    from .epidemiology.cli import main as epi
    from .ingestion.cli import main as ingest
    from .linkage.cli import main as sites
    from .normalization.terminology.cli import main as mesh
    from .scoring.cli import main as rank
    from .storage.__main__ import main as db

    return {"mesh": mesh, "ingest": ingest, "sites": sites, "report": report, "rank": rank, "serve": serve, "epi": epi,
            "db": db, "config": _config}


def _config(argv: Sequence[str]) -> int:
    from .config import load_settings
    from .storage.database import resolve_db_path

    s = load_settings()
    print(f"engine version : {ENGINE_VERSION}")
    print(f"config file    : {s.config_file or '(none — built-in defaults)'}")
    print(f"database       : {resolve_db_path()}")
    print(f"MeSH index dir : {s.mesh_index_dir}")
    print(f"MeSH source dir: {s.mesh_source_dir}")
    print(f"transport      : {s.transport}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    groups = _groups()
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if args[0] in ("-V", "--version"):
        print(ENGINE_VERSION)
        return 0
    group = groups.get(args[0])
    if group is None:
        print(f"unknown group {args[0]!r} — choose from: {', '.join(groups)}", file=sys.stderr)
        return 2
    try:
        return group(args[1:])
    except BrokenPipeError:  # output piped into `head` etc.
        sys.stderr.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

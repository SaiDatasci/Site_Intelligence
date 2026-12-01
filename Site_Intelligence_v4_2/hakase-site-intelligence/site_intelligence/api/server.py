"""
`main.py serve` — run the API with uvicorn.

    python main.py serve                          127.0.0.1:8100, one worker
    python main.py serve --host 0.0.0.0 --port 8100 --workers 2
    python main.py serve --reload                 development: restart on code changes

Keys: SITE_INTEL_API_KEYS / SITE_INTEL_ADMIN_KEYS (comma-separated). For local development
without keys: SITE_INTEL_ALLOW_ANONYMOUS=1. Each worker holds its own cache and MeSH index.
"""
from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from ..config import load_settings
from ..storage.database import MigrationError, discover_migrations, resolve_db_path, schema_version_of


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py serve", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1; 0.0.0.0 = all)")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--reload", action="store_true", help="development only")
    parser.add_argument("--log-level", default="info", choices=("debug", "info", "warning", "error"))
    args = parser.parse_args(argv)

    import uvicorn  # imported here so the other commands never need it

    db = resolve_db_path()
    if not db.is_file():
        print(f"error: no database at {db} — run `python main.py db init` (and ingest data) first", file=sys.stderr)
        return 2
    expected = len(discover_migrations())
    if schema_version_of(db) != expected:
        print(f"error: database schema {schema_version_of(db)} ≠ {expected} — run `python main.py db init`",
              file=sys.stderr)
        return 2
    api = load_settings().api
    if not (api.api_keys or api.admin_keys) and not api.allow_anonymous:
        print("error: no API keys configured — set SITE_INTEL_API_KEYS (and SITE_INTEL_ADMIN_KEYS), "
              "or SITE_INTEL_ALLOW_ANONYMOUS=1 for local development", file=sys.stderr)
        return 2
    if api.allow_anonymous:
        print("warning: anonymous access is ON — development only", file=sys.stderr)

    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        uvicorn.run("site_intelligence.api.app:create_app", factory=True, host=args.host, port=args.port,
                    workers=args.workers, reload=args.reload, log_level=args.log_level)
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0

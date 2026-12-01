"""
Storage administration.

    python main.py db init     [--db PATH]   create / migrate the database
    python -m site_intelligence.storage status   [--db PATH]   schema version, row counts, recent runs
    python -m site_intelligence.storage check    [--db PATH]   integrity and foreign-key checks
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .database import MigrationError, connect, discover_migrations, migrate, resolve_db_path, schema_version
from .sqlite_repository import SqliteTrialRepository


def cmd_init(args: argparse.Namespace) -> int:
    path = resolve_db_path(args.db)
    conn = connect(path)
    try:
        applied = migrate(conn)
        version = schema_version(conn)
    finally:
        conn.close()
    if applied:
        for m in applied:
            print(f"applied {m.version:04d}_{m.name}")
    else:
        print("already up to date")
    print(f"{path}: schema version {version}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    repo = SqliteTrialRepository(args.db, migrate_on_open=False)
    report = repo.stats()
    report["latest_migration_available"] = len(discover_migrations())
    report["recent_runs"] = [
        {"registry": r.registry, "status": r.status, "started_at": r.started_at,
         "watermark_after": r.watermark_after, "new": r.records_new, "updated": r.records_updated,
         "failed": r.records_failed}
        for r in repo.recent_runs(5)
    ]
    print(json.dumps(report, indent=2))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    conn = connect(resolve_db_path(args.db))
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    print(f"integrity_check : {integrity}")
    print(f"foreign keys    : {'ok' if not fk_problems else f'{len(fk_problems)} violation(s)'}")
    print(f"journal_mode    : {journal}")
    return 0 if integrity == "ok" and not fk_problems else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py db", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func, help_text in (
        ("init", cmd_init, "create or migrate the database"),
        ("status", cmd_status, "schema version, counts and recent runs"),
        ("check", cmd_check, "integrity and foreign-key checks"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--db", help="database path (default: $SITE_INTEL_DB or data/site_intelligence.sqlite3)")
        p.set_defaults(func=func)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

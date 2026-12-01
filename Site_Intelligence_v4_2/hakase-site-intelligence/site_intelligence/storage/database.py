"""
SQLite connection settings and the migration runner.

Concurrency model (matches the deployment: one PM2 API process + one
ingestion worker): WAL journal so readers never block the writer, a busy
timeout for the rare writer/writer overlap, and one short-lived connection
per unit of work. Transactions are explicit (``isolation_level=None``).

Migrations are ``storage/migrations/NNNN_name.sql`` files applied in order,
each in its own transaction. Their SHA-256 is recorded; editing an applied
migration is detected and refused — add a new migration instead.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_DB_PATH = Path("data/site_intelligence.sqlite3")
DB_PATH_ENV = "SITE_INTEL_DB"
MIGRATIONS_DIR = Path(__file__).with_name("migrations")
BUSY_TIMEOUT_MS = 10_000
_MIGRATION_FILE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


class MigrationError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def resolve_db_path(path: str | Path | None = None) -> Path:
    """Explicit path > $SITE_INTEL_DB > config file (``[paths] database``) > data/site_intelligence.sqlite3."""
    if path is not None:
        return Path(path)
    env = os.environ.get(DB_PATH_ENV)
    if env:
        return Path(env)
    from ..config import load_settings  # local import: config is optional for library use

    return load_settings().db_path


def connect(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, mode: str = "IMMEDIATE") -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE … COMMIT, rolling back on any exception."""
    conn.execute(f"BEGIN {mode}")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


# ── Migrations ─────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations: list[Migration] = []
    for file in sorted(directory.glob("*.sql")):
        match = _MIGRATION_FILE.match(file.name)
        if not match:
            raise MigrationError(f"badly named migration file: {file.name} (expected NNNN_name.sql)")
        migrations.append(Migration(int(match.group(1)), match.group(2), file.read_text(encoding="utf-8")))
    versions = [m.version for m in migrations]
    if len(versions) != len(set(versions)):
        raise MigrationError("duplicate migration version numbers")
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"migration versions must be contiguous from 0001, found {versions}")
    return migrations


def _ensure_version_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
               version     INTEGER PRIMARY KEY,
               name        TEXT NOT NULL,
               checksum    TEXT NOT NULL,
               applied_at  TEXT NOT NULL
           )"""
    )


def applied_migrations(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    _ensure_version_table(conn)
    return {row["version"]: row for row in conn.execute("SELECT * FROM schema_migrations ORDER BY version")}


def migrate(conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Apply pending migrations; verify checksums of applied ones. Returns what was applied."""
    available = discover_migrations(directory)
    applied = applied_migrations(conn)

    for version, row in applied.items():
        known = next((m for m in available if m.version == version), None)
        if known is None:
            raise MigrationError(f"database has migration {version:04d} that this code does not know")
        if row["checksum"] != known.checksum:
            raise MigrationError(
                f"migration {version:04d}_{known.name} was modified after being applied; "
                "restore it and add a new migration instead"
            )

    newly_applied: list[Migration] = []
    for migration in available:
        if migration.version in applied:
            continue
        try:
            conn.executescript(f"BEGIN IMMEDIATE;\n{migration.sql}")
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
                (migration.version, migration.name, migration.checksum, utc_now()),
            )
            conn.execute("COMMIT")
        except Exception as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(f"migration {migration.version:04d}_{migration.name} failed: {exc}") from exc
        newly_applied.append(migration)
    return newly_applied


def schema_version(conn: sqlite3.Connection) -> int:
    applied = applied_migrations(conn)
    return max(applied, default=0)


def schema_version_of(path: str | Path) -> int:
    conn = connect(path)
    try:
        return schema_version(conn)
    finally:
        conn.close()

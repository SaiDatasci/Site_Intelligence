"""
Storage layer: SQLite registry store behind the ``TrialRepository`` interface.

    repo = SqliteTrialRepository()          # data/site_intelligence.sqlite3 or $SITE_INTEL_DB
    repo.upsert_trials(records)

Depends on ``site_intelligence.models`` only.
"""
from .database import DB_PATH_ENV, DEFAULT_DB_PATH, MigrationError, connect, migrate, resolve_db_path, schema_version
from .repository import (
    AreaTrialRow,
    BatchResult,
    IngestionRun,
    QualityIssue,
    RawPayload,
    RecruitingSource,
    RunStatus,
    TrialRepository,
    UpsertOutcome,
)
from .sqlite_repository import SqliteTrialRepository

__all__ = [
    "DB_PATH_ENV", "DEFAULT_DB_PATH", "MigrationError", "connect", "migrate", "resolve_db_path",
    "schema_version", "AreaTrialRow", "BatchResult", "IngestionRun", "QualityIssue", "RawPayload",
    "RecruitingSource", "RunStatus", "TrialRepository", "UpsertOutcome", "SqliteTrialRepository",
]

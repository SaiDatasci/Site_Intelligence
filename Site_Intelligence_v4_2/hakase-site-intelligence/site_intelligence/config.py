"""
Central configuration for the standalone Site Intelligence service.

Resolution order for every setting (highest first):
  1. explicit argument / CLI flag
  2. environment variable           SITE_INTEL_DB, SITE_INTEL_DATA_DIR, SITE_INTEL_TRANSPORT, …
  3. config file                    $SITE_INTEL_CONFIG, else ./site_intelligence.toml
  4. built-in default               (shown below)

Paths in the config file are relative to the file's own directory, so the repo
can be run from anywhere.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONFIG_ENV = "SITE_INTEL_CONFIG"
DEFAULT_CONFIG_NAME = "site_intelligence.toml"


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("data")
    db_path: Path = Path("data/site_intelligence.sqlite3")
    mesh_index_dir: Path = Path("data/terminology")
    mesh_source_dir: Path = Path("data/terminology/source")
    transport: str = "auto"            # auto | urllib | curl
    batch_size: int = 200
    ctgov_page_size: int = 200
    ctis_page_size: int = 20
    config_file: Path | None = None
    api: ApiSettings = field(default_factory=lambda: ApiSettings())
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ApiSettings:
    """
    HTTP API settings. Keys are read from the environment ONLY (never from the config file):
      SITE_INTEL_API_KEYS    comma-separated keys for read endpoints
      SITE_INTEL_ADMIN_KEYS  comma-separated keys for /v1/admin/* (site review decisions)
    Without keys every request is refused, unless ``allow_anonymous`` is true (development only).
    """

    api_keys: frozenset[str] = frozenset()
    admin_keys: frozenset[str] = frozenset()
    allow_anonymous: bool = False
    cors_origins: tuple[str, ...] = ()
    cache_runs: int = 64                 # recommendation runs kept in memory (LRU)
    max_concurrent_runs: int = 2         # SMAA runs computed at the same time
    default_limit: int = 50              # sites returned per recommendation unless ?limit=
    max_limit: int = 500


def _keys(env: str) -> frozenset[str]:
    return frozenset(k.strip() for k in os.environ.get(env, "").split(",") if k.strip())


def _config_path() -> Path | None:
    explicit = os.environ.get(CONFIG_ENV)
    if explicit:
        return Path(explicit)
    local = Path.cwd() / DEFAULT_CONFIG_NAME
    return local if local.is_file() else None


def load_settings() -> Settings:
    """Read the config file (if any) and apply environment overrides. Cheap; call when needed."""
    path = _config_path()
    raw: dict[str, Any] = {}
    base = Path.cwd()
    if path is not None:
        if not path.is_file():
            raise FileNotFoundError(f"config file not found: {path} (from ${CONFIG_ENV})")
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
        base = path.resolve().parent

    paths = raw.get("paths", {})
    ingestion = raw.get("ingestion", {})
    api = raw.get("api", {})

    def _path(key: str, default: str, env: str) -> Path:
        value = os.environ.get(env) or paths.get(key) or default
        candidate = Path(value)
        return candidate if candidate.is_absolute() or os.environ.get(env) else base / candidate

    data_dir = _path("data_dir", "data", "SITE_INTEL_DATA_DIR")
    return Settings(
        data_dir=data_dir,
        db_path=_path("database", str(Path(paths.get("data_dir", "data")) / "site_intelligence.sqlite3"),
                      "SITE_INTEL_DB"),
        mesh_index_dir=_path("mesh_index_dir", "data/terminology", "SITE_INTEL_MESH_DIR"),
        mesh_source_dir=_path("mesh_source_dir", "data/terminology/source", "SITE_INTEL_MESH_SOURCE"),
        transport=os.environ.get("SITE_INTEL_TRANSPORT") or ingestion.get("transport", "auto"),
        batch_size=int(ingestion.get("batch_size", 200)),
        ctgov_page_size=int(ingestion.get("ctgov_page_size", 200)),
        ctis_page_size=int(ingestion.get("ctis_page_size", 20)),
        config_file=path,
        api=ApiSettings(
            api_keys=_keys("SITE_INTEL_API_KEYS"),
            admin_keys=_keys("SITE_INTEL_ADMIN_KEYS"),
            allow_anonymous=(os.environ.get("SITE_INTEL_ALLOW_ANONYMOUS", "").lower() in ("1", "true", "yes")
                             or bool(api.get("allow_anonymous", False))),
            cors_origins=tuple(api.get("cors_origins", ())),
            cache_runs=int(api.get("cache_runs", 64)),
            max_concurrent_runs=int(api.get("max_concurrent_runs", 2)),
            default_limit=int(api.get("default_limit", 50)),
            max_limit=int(api.get("max_limit", 500)),
        ),
        extra={k: v for k, v in raw.items() if k not in ("paths", "ingestion", "api")},
    )

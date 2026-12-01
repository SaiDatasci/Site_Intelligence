"""
Per-application state: settings, repository, the MeSH matcher (loaded once, lazily),
an LRU of recommendation runs, and a semaphore limiting concurrent SMAA computations.
"""
from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from .. import ENGINE_VERSION
from ..config import Settings
from ..normalization.terminology.matcher import MeshMatcher
from ..normalization.terminology.mesh_index import MeshIndex, MeshIndexError
from ..storage.repository import TrialRepository


class LruCache:
    """Small thread-safe LRU. Keys embed the data version, so stale entries are never served."""

    def __init__(self, capacity: int) -> None:
        self.capacity = max(1, capacity)
        self._items: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        with self._lock:
            if key not in self._items:
                return None
            self._items.move_to_end(key)
            return self._items[key]

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self.capacity:
                self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)


def cache_key(kind: str, payload: Any, data_version: str) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    digest = hashlib.sha256(f"{kind}|{ENGINE_VERSION}|{data_version}|{canonical}".encode()).hexdigest()
    return f"{kind}_{digest[:20]}"


@dataclass
class AppState:
    settings: Settings
    repo: TrialRepository
    mesh_index_path: str | None = None
    runs: LruCache = field(init=False)
    areas: LruCache = field(init=False)
    compute: threading.BoundedSemaphore = field(init=False)
    _matcher: MeshMatcher | None = field(default=None, init=False)
    _matcher_error: str | None = field(default=None, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        self.runs = LruCache(self.settings.api.cache_runs)
        self.areas = LruCache(self.settings.api.cache_runs)
        self.compute = threading.BoundedSemaphore(max(1, self.settings.api.max_concurrent_runs))

    @property
    def matcher(self) -> MeshMatcher:
        """The MeSH matcher, loaded on first use (≈0.5 s). Raises MeshIndexError → HTTP 503."""
        if self._matcher is None:
            with self._lock:
                if self._matcher is None:
                    self._matcher = MeshMatcher(MeshIndex.load(self._index_path()))
        return self._matcher

    def matcher_or_none(self) -> MeshMatcher | None:
        try:
            return self.matcher
        except (MeshIndexError, FileNotFoundError):
            return None

    def _index_path(self) -> str:
        if self.mesh_index_path:
            return self.mesh_index_path
        candidates = sorted(self.settings.mesh_index_dir.glob("mesh_index_*.json.gz"))
        if not candidates:
            raise MeshIndexError(f"no MeSH index in {self.settings.mesh_index_dir} — run `main.py mesh build`")
        return str(candidates[-1])

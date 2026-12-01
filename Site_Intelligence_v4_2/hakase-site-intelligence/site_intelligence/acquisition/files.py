"""Read saved registry JSON: single records or search pages ({"studies": [...]})."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def iter_json_records(directory: str | Path, *, list_key: str = "studies") -> Iterator[tuple[Path, dict[str, Any]]]:
    root = Path(directory)
    if not root.is_dir():
        raise FileNotFoundError(f"not a directory: {root}")
    for path in sorted(root.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get(list_key), list):
            for record in data[list_key]:
                yield path, record
        elif isinstance(data, dict):
            yield path, data

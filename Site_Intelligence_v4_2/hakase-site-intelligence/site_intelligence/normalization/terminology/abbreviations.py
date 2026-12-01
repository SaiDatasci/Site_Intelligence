"""
Curated clinical abbreviations → MeSH descriptors.

MeSH itself lists few disease abbreviations as entry terms (e.g. neither
"NSCLC" nor "ALL" resolve on MeSH 2026), yet trial condition fields use
them constantly. This table fills that gap.

Rows map an abbreviation to a MeSH descriptor NAME, not an ID. Names are
resolved against the loaded index at start-up; any name that does not
resolve (typo, or renamed in a newer MeSH release) is reported by
``main.py mesh abbreviations`` and simply not used — a wrong row can
never produce a wrong match.

Ambiguous abbreviations (AD, MS, MM, CD, AF, …) are deliberately excluded.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from .mesh_index import MeshIndex
from .text import normalize

DEFAULT_TABLE = Path(__file__).with_name("abbreviations.csv")


@dataclass(frozen=True, slots=True)
class AbbreviationRow:
    abbreviation: str
    mesh_name: str
    note: str = ""


@dataclass
class AbbreviationTable:
    """Resolved table: normalised abbreviation key → MeSH UIs."""

    resolved: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unresolved: list[AbbreviationRow] = field(default_factory=list)
    rows: list[AbbreviationRow] = field(default_factory=list)

    def lookup(self, key: str) -> tuple[str, ...]:
        return self.resolved.get(key, ())

    def __len__(self) -> int:
        return len(self.resolved)


def read_rows(path: str | Path = DEFAULT_TABLE) -> list[AbbreviationRow]:
    rows: list[AbbreviationRow] = []
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for raw in csv.DictReader(fh):
            abbr = (raw.get("abbreviation") or "").strip()
            name = (raw.get("mesh_descriptor_name") or "").strip()
            if abbr and name:
                rows.append(AbbreviationRow(abbr, name, (raw.get("note") or "").strip()))
    return rows


def build_table(index: MeshIndex, rows: list[AbbreviationRow] | None = None) -> AbbreviationTable:
    """Resolve each row's descriptor name to UIs using the index's name keys."""
    rows = read_rows() if rows is None else rows
    resolved: dict[str, set[str]] = {}
    unresolved: list[AbbreviationRow] = []
    for row in rows:
        uids = index.name_keys.get(normalize(row.mesh_name))
        if not uids:
            unresolved.append(row)
            continue
        resolved.setdefault(normalize(row.abbreviation), set()).update(uids)
    return AbbreviationTable(
        resolved={k: tuple(sorted(v)) for k, v in resolved.items()},
        unresolved=unresolved,
        rows=rows,
    )

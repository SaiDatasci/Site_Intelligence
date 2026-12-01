"""
Parse CTIS therapeutic areas, which CTIS expresses as MeSH categories:

    "Diseases [C] - Neoplasms [C04]"  →  ["C04"]

Only second-level tree prefixes (letter + two digits) are kept; a bare
top-level category such as "[C]" is too broad to constrain matching.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

_BRANCH = re.compile(r"\[([A-Z]\d{2})\]")


def parse_branches(values: Iterable[str]) -> list[str]:
    found: set[str] = set()
    for value in values:
        found.update(_BRANCH.findall(value or ""))
    return sorted(found)

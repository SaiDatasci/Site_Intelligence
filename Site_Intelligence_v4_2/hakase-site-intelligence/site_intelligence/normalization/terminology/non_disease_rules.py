"""
Recognise condition strings that describe no disease (healthy-volunteer,
bioequivalence, drug-interaction and "not applicable" trials).

Seed patterns come from real CTIS condition values, e.g.
  "Not applicable (submitted trial is a bioequivalence study in healthy subject)."
  "NA - healthy volunteers"
  "Healthy participants (part 1 and part 2)"
Such trials still count toward a site's Phase I experience but are excluded
from indication alignment and competition.
"""
from __future__ import annotations

import re

_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        r"^\s*(n\s*/?\s*a|not\s+applicable)\b",
        r"\bhealthy\s+(adult\s+|male\s+|female\s+|elderly\s+|japanese\s+|chinese\s+)?"
        r"(volunteers?|subjects?|participants?|individuals?|people|persons?|adults?)\b",
        r"\bbio\s*-?\s*equivalence\b",
        r"\b(drug\s*-\s*drug|drug\s+drug|food\s*-?\s*effect)\s+(interaction\s+)?stud(y|ies)\b",
    )
)


def is_non_disease(text: str) -> bool:
    lowered = text.casefold()
    return any(p.search(lowered) for p in _PATTERNS)

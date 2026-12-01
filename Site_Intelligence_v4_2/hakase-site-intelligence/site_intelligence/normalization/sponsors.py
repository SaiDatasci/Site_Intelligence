"""
Sponsor name keys, alias resolution and class inference.

``sponsor_match_key`` gives the raw key ("glaxosmithkline research development");
``canonical_sponsor_key`` resolves aliases from ``data/sponsor_aliases.csv``
("gsk", "glaxosmithkline research development" → "glaxosmithkline") so one
company is counted once in sponsor statistics. Alias rows are either ``exact``
(the whole key) or ``first_token`` (distinctive brand words only).
"""
from __future__ import annotations

import csv
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from ..models.enums import ClassSource, SponsorClass

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
# Trailing words removed from match keys only (display names are never changed).
_LEGAL_SUFFIXES = frozenset({
    "inc", "incorporated", "llc", "ltd", "limited", "plc", "corp", "corporation", "co", "company",
    "gmbh", "ag", "kg", "se", "sa", "sas", "sarl", "spa", "srl", "bv", "nv", "ab", "as", "asa", "oy",
    "oyj", "kk", "pty", "lp", "llp", "pharmaceuticals", "pharmaceutical", "pharma", "group", "holdings",
})
_ACADEMIC = re.compile(
    r"\b(universit\w*|hospital\w*|klinikum|clinic\w*|institute of technology|medical (center|centre|college|school)"
    r"|school of medicine|faculty|college|health (system|sciences? (center|centre))|cancer (center|centre|institute)"
    r"|charit[eé]|assistance publique|ospedal\w*|hopital|h[oô]pital|krankenhaus|universitair)\b",
    re.IGNORECASE,
)


def sponsor_match_key(name: str) -> str:
    """'Novartis Pharmaceuticals' → 'novartis'; 'Vir Biotechnology, Inc.' → 'vir biotechnology'."""
    decomposed = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    tokens = [t for t in _NON_ALNUM.split(text) if t]
    while len(tokens) > 1 and tokens[-1] in _LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens) or text.strip()


def infer_sponsor_class(name: str, registry_class: SponsorClass) -> tuple[SponsorClass, ClassSource]:
    """
    Keep a specific registry class; refine the catch-all OTHER only when the
    name clearly denotes an academic/hospital sponsor (flagged INFERRED).
    """
    if registry_class not in (SponsorClass.OTHER, SponsorClass.UNKNOWN):
        return registry_class, ClassSource.REGISTRY
    if _ACADEMIC.search(name):
        return SponsorClass.ACADEMIC_OR_HOSPITAL, ClassSource.INFERRED
    if registry_class is SponsorClass.OTHER:
        return SponsorClass.OTHER, ClassSource.REGISTRY
    return SponsorClass.UNKNOWN, ClassSource.UNKNOWN


_ALIAS_TABLE = Path(__file__).with_name("data") / "sponsor_aliases.csv"
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


@lru_cache(maxsize=1)
def _aliases() -> tuple[dict[str, str], dict[str, str]]:
    exact: dict[str, str] = {}
    first: dict[str, str] = {}
    with _ALIAS_TABLE.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            alias = sponsor_match_key(row["alias"])
            canonical = sponsor_match_key(row["canonical"])
            (first if row["match"].strip() == "first_token" else exact)[alias] = canonical
    return exact, first


def canonical_sponsor_key(name: str) -> str:
    """Alias-resolved key: 'GSK' / 'Glaxosmithkline Research & Development Limited' → 'glaxosmithkline'."""
    key = sponsor_match_key(name)
    exact, first = _aliases()
    if key in exact:
        return exact[key]
    head = key.split(" ", 1)[0]
    return first.get(head, key)


def sponsor_initials(name: str) -> str:
    """'GlaxoSmithKline' → 'gsk', 'Bristol-Myers Squibb' → 'bms', 'AstraZeneca' → 'az'."""
    words = [w for part in re.split(r"[^0-9A-Za-z]+", _CAMEL.sub(" ", name)) for w in part.split() if w]
    words = [w for w in words if w.casefold() not in _LEGAL_SUFFIXES]
    return "".join(w[0] for w in words).casefold()

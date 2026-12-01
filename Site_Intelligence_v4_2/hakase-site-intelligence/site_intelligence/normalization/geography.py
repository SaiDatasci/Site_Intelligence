"""
Country and city normalisation.

Countries: registry spelling → ISO 3166-1 alpha-2 via ``data/countries.csv``
(ISO names, official/common names and registry aliases such as
"Turkey (Türkiye)" or "Korea, Republic of"). Lookups ignore case, accents
and punctuation.

Cities: deterministic cleanup (case, accents, whitespace, French "CEDEX" postal
suffixes) plus a country-scoped alias table (``data/city_aliases.csv``: Sevilla →
seville, München → munich, Donostia → san sebastian, …) so that registries using
different names for one city produce one city key. Gazetteer matching (München ↔ Munich, CABA ↔ Buenos Aires) is a
later, swappable step.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

_COUNTRY_TABLE = Path(__file__).with_name("data") / "countries.csv"
_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_CEDEX = re.compile(r"\s+cedex(\s+\d+)?\s*$", re.IGNORECASE)


def _country_key(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    return " ".join(_NON_ALNUM.split(ascii_only)).strip()


@lru_cache(maxsize=1)
def _countries() -> dict[str, str]:
    with _COUNTRY_TABLE.open(newline="", encoding="utf-8") as fh:
        return {_country_key(row["name"]): row["iso2"] for row in csv.DictReader(fh)}


@lru_cache(maxsize=1)
def _iso_codes() -> frozenset[str]:
    return frozenset(_countries().values())


def country_to_iso(raw: str | None) -> str | None:
    """
    'United States' → 'US', 'Turkey (Türkiye)' → 'TR', 'AU' → 'AU' (registries such as
    CTIS already supply ISO codes); None if unknown (caller logs a quality issue).
    """
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    if len(text) == 2 and text.isalpha() and text.isupper() and text in _iso_codes():
        return text
    return _countries().get(_country_key(text))


_CITY_ALIAS_TABLE = Path(__file__).with_name("data") / "city_aliases.csv"


@lru_cache(maxsize=1)
def _city_aliases() -> tuple[dict[tuple[str, str], str], dict[str, set[str]]]:
    """(alias, country) → canonical  and  canonical → {aliases} (country-scoped)."""
    to_canonical: dict[tuple[str, str], str] = {}
    aliases_of: dict[str, set[str]] = {}
    with _CITY_ALIAS_TABLE.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            alias, canonical = _fold_city(row["alias"]), _fold_city(row["canonical"])
            country = row["country"].strip().upper()
            to_canonical[(alias, country)] = canonical
            aliases_of.setdefault(canonical, set()).add(alias)
    return to_canonical, aliases_of


def city_aliases_of(city: str | None) -> set[str]:
    """Other names of a (normalised) city — e.g. "seville" → {"sevilla"}. Empty if none known."""
    if not city:
        return set()
    return set(_city_aliases()[1].get(city, set()))


def _fold_city(raw: str) -> str:
    decomposed = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", raw))
    folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _CEDEX.sub("", " ".join(folded.split())).strip(" ,.;-").casefold()


def normalize_city(raw: str | None, country_iso: str | None = None) -> str | None:
    """
    Deterministic city key text: case-folded, accents removed, whitespace collapsed,
    French "CEDEX" postal suffixes dropped. Accent folding matters across registries:
    CTIS "Pozuelo De Alarcon" and ClinicalTrials.gov "Pozuelo de Alarcón" are one city.
    """
    if raw is None:
        return None
    cleaned = _fold_city(raw)
    if not cleaned:
        return None
    if country_iso:  # registry spellings of one city share a key: "Sevilla" ≡ "Seville"
        cleaned = _city_aliases()[0].get((cleaned, country_iso.upper()), cleaned)
    return cleaned

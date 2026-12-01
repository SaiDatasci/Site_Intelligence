"""
Identifier formats and deterministic key builders.

Formats
-------
trial_uid     "<REGISTRY>:<registry_id>"           e.g. "CTGOV:NCT05356741"
location_uid  "<trial_uid>#<ordinal>"              e.g. "CTIS:2024-516010-38-00#3"
city_key      "<ISO2>|<normalised city>"           e.g. "ES|madrid", "FR|__unspecified__"
site_id       "site_<16 hex>"                      provisional, deterministic

The key builders apply only *minimal, deterministic* canonicalisation
(Unicode NFKC, case-fold, whitespace collapse). Real city/organisation
normalisation (gazetteer, transliteration, legal suffixes) belongs to the
normalisation layer, which passes already-normalised strings in here.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata

from .enums import Registry, SecondaryIdType

# Registry identifier patterns.
NCT_PATTERN = re.compile(r"^NCT\d{8}$")
EU_CT_PATTERN = re.compile(r"^\d{4}-\d{6}-\d{2}-\d{2}$")   # e.g. 2024-516010-38-00
EUDRACT_PATTERN = re.compile(r"^\d{4}-\d{6}-\d{2}$")       # e.g. 2021-004731-91

ISO2_PATTERN = re.compile(r"^[A-Z]{2}$")
SITE_ID_PATTERN = re.compile(r"^site_[0-9a-f]{16}$")
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")

UID_SEPARATOR = ":"
LOCATION_SEPARATOR = "#"
CITY_KEY_SEPARATOR = "|"
CITY_NOT_SPECIFIED = "__unspecified__"

_REGISTRY_PATTERNS: dict[Registry, re.Pattern[str]] = {
    Registry.CTGOV: NCT_PATTERN,
    Registry.CTIS: EU_CT_PATTERN,
}


class IdentifierError(ValueError):
    """Raised when an identifier does not match its registry's format."""


# ── Basic canonicalisation ─────────────────────────────────────────────────
def canonical_text(value: str) -> str:
    """NFKC-normalise, case-fold and collapse whitespace. Deterministic and lossless enough for keys."""
    folded = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(folded.split())


def normalize_registry_id(registry: Registry, raw_id: str) -> str:
    """Trim and upper-case a registry ID, then validate it against the registry's format."""
    candidate = raw_id.strip().upper()
    pattern = _REGISTRY_PATTERNS[registry]
    if not pattern.match(candidate):
        raise IdentifierError(f"{candidate!r} is not a valid {registry.value} identifier")
    return candidate


# ── Trial UIDs ─────────────────────────────────────────────────────────────
def make_trial_uid(registry: Registry, registry_id: str) -> str:
    return f"{registry.value}{UID_SEPARATOR}{normalize_registry_id(registry, registry_id)}"


def parse_trial_uid(trial_uid: str) -> tuple[Registry, str]:
    """Split and validate a trial UID. Raises IdentifierError on any malformed input."""
    prefix, sep, registry_id = trial_uid.partition(UID_SEPARATOR)
    if not sep:
        raise IdentifierError(f"{trial_uid!r} has no registry prefix")
    try:
        registry = Registry(prefix)
    except ValueError as exc:
        raise IdentifierError(f"Unknown registry prefix {prefix!r}") from exc
    if normalize_registry_id(registry, registry_id) != registry_id:
        raise IdentifierError(f"{trial_uid!r} is not in canonical form")
    return registry, registry_id


def is_valid_trial_uid(trial_uid: str) -> bool:
    try:
        parse_trial_uid(trial_uid)
    except IdentifierError:
        return False
    return True


# ── Secondary IDs ──────────────────────────────────────────────────────────
def classify_secondary_id(raw_value: str) -> tuple[SecondaryIdType, str]:
    """
    Recognise registry identifiers among free-text secondary IDs.

    Returns the detected type and the canonical value. Anything that is not a
    known registry format is returned as OTHER with whitespace trimmed; sponsor
    protocol numbers are classified by the extractor, which knows the field it read.
    """
    value = raw_value.strip()
    upper = value.upper()
    if NCT_PATTERN.match(upper):
        return SecondaryIdType.NCT, upper
    if EU_CT_PATTERN.match(upper):
        return SecondaryIdType.EU_CT, upper
    if EUDRACT_PATTERN.match(upper):
        return SecondaryIdType.EUDRACT, upper
    return SecondaryIdType.OTHER, value


# ── Locations, cities, sites ───────────────────────────────────────────────
def make_location_uid(trial_uid: str, ordinal: int) -> str:
    if ordinal < 0:
        raise IdentifierError("Location ordinal must be >= 0")
    return f"{trial_uid}{LOCATION_SEPARATOR}{ordinal}"


def make_city_key(country_iso: str, city_normalized: str | None) -> str:
    """
    Build the area key used by every city-level metric.

    A ``None`` or blank city produces the country's "city not specified" key,
    so country-only records stay visible in country totals without being
    placed in any city.
    """
    iso = country_iso.strip().upper()
    if not ISO2_PATTERN.match(iso):
        raise IdentifierError(f"{country_iso!r} is not an ISO 3166-1 alpha-2 code")
    city = canonical_text(city_normalized) if city_normalized else ""
    if CITY_KEY_SEPARATOR in city:
        raise IdentifierError(f"City name may not contain {CITY_KEY_SEPARATOR!r}")
    return f"{iso}{CITY_KEY_SEPARATOR}{city or CITY_NOT_SPECIFIED}"


def make_provisional_site_id(
    organisation_normalized: str,
    address_normalized: str | None,
    city_key: str,
) -> str:
    """
    Deterministic site ID from organisation + address + city key.

    Organisation alone is not enough: the same organisation name appears in
    different cities (e.g. one university clinic with campuses in two cities).
    This ID is *provisional*: the linkage layer may later merge provisional IDs
    into a canonical site after entity resolution.
    """
    if not organisation_normalized.strip():
        raise IdentifierError("A site ID requires an organisation name")
    material = CITY_KEY_SEPARATOR.join(
        [
            canonical_text(organisation_normalized),
            canonical_text(address_normalized) if address_normalized else "",
            city_key,
        ]
    )
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
    return f"site_{digest}"

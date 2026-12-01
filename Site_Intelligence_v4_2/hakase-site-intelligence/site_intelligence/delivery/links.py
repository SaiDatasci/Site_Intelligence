"""
Outbound links to source registries.

This is the ONLY place that builds registry URLs. Routers, serialisers and
the frontend must use these values rather than concatenating strings.
"""
from __future__ import annotations

from urllib.parse import quote

from ..models.enums import Registry, SecondaryIdType
from ..models.identifiers import (
    EU_CT_PATTERN,
    EUDRACT_PATTERN,
    NCT_PATTERN,
    normalize_registry_id,
)

CTGOV_STUDY_URL = "https://clinicaltrials.gov/study/{registry_id}"
CTIS_VIEW_URL = "https://euclinicaltrials.eu/ctis-public/view/{registry_id}"
# Legacy EU Clinical Trials Register (EudraCT-era trials); search by EudraCT number.
EUCTR_SEARCH_URL = "https://www.clinicaltrialsregister.eu/ctr-search/search?query={registry_id}"

_REGISTRY_TEMPLATES: dict[Registry, str] = {
    Registry.CTGOV: CTGOV_STUDY_URL,
    Registry.CTIS: CTIS_VIEW_URL,
}


def registry_url(registry: Registry, registry_id: str) -> str:
    """Public record URL for a trial in its registry of record (ID is validated)."""
    canonical = normalize_registry_id(registry, registry_id)
    return _REGISTRY_TEMPLATES[registry].format(registry_id=quote(canonical, safe="-"))


def secondary_id_url(id_type: SecondaryIdType, value: str) -> str | None:
    """
    URL for a secondary registration, or None when no public record page exists
    (e.g. sponsor protocol numbers) or the value is malformed.
    """
    upper = value.strip().upper()
    if id_type is SecondaryIdType.NCT and NCT_PATTERN.match(upper):
        return CTGOV_STUDY_URL.format(registry_id=upper)
    if id_type is SecondaryIdType.EU_CT and EU_CT_PATTERN.match(upper):
        return CTIS_VIEW_URL.format(registry_id=upper)
    if id_type is SecondaryIdType.EUDRACT and EUDRACT_PATTERN.match(upper):
        return EUCTR_SEARCH_URL.format(registry_id=quote(upper, safe="-"))
    return None

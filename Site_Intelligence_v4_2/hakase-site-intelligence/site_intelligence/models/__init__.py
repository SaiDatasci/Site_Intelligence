"""Canonical domain models. Pure data + invariants: no I/O, no other-layer imports."""
from . import enums as _enums
from .enums import *  # noqa: F401,F403  (enums are the shared vocabulary)
from .identifiers import (
    CITY_NOT_SPECIFIED,
    IdentifierError,
    canonical_text,
    classify_secondary_id,
    is_valid_trial_uid,
    make_city_key,
    make_location_uid,
    make_provisional_site_id,
    make_trial_uid,
    normalize_registry_id,
    parse_trial_uid,
)
from .provenance import Provenance
from .source_record import (
    SourceCountryStatus,
    SourceInvestigator,
    SourceLocation,
    SourceRecord,
    SourceSponsor,
)
from .time_window import TimeWindow
from .trial_record import (
    ConditionRef,
    CountryStatus,
    Enrollment,
    Investigator,
    InvestigatorContact,
    SecondaryId,
    Sponsor,
    StatusFacets,
    TerminationInfo,
    TrialLocation,
    TrialRecord,
)
from .values import GeoPoint, MissingField, PartialDate

__all__ = [
    "CITY_NOT_SPECIFIED", "IdentifierError", "canonical_text", "classify_secondary_id",
    "is_valid_trial_uid", "make_city_key", "make_location_uid", "make_provisional_site_id",
    "make_trial_uid", "normalize_registry_id", "parse_trial_uid",
    "Provenance", "SourceCountryStatus", "SourceInvestigator", "SourceLocation", "SourceRecord", "SourceSponsor",
    "Investigator", "InvestigatorContact",
    "TimeWindow", "ConditionRef", "CountryStatus", "Enrollment", "SecondaryId", "Sponsor",
    "StatusFacets", "TerminationInfo", "TrialLocation", "TrialRecord",
    "GeoPoint", "MissingField", "PartialDate",
]

# Re-export every public enum / constant from enums.py.
__all__ += [name for name in vars(_enums) if not name.startswith("_") and name.isidentifier()
            and name[0].isupper() and name not in {"StrEnum"}]

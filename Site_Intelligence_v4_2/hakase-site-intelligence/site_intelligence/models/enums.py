"""
Controlled vocabularies shared by every layer.

All enums are ``StrEnum`` so values serialise as readable strings in JSON,
the database and logs. Values are part of the public data contract:
renaming a member is a breaking change and requires a migration.
"""
from __future__ import annotations

from enum import StrEnum


# ── Sources ────────────────────────────────────────────────────────────────
class Registry(StrEnum):
    """Registry of record. The acquisition channel is stored in provenance, never here."""

    CTGOV = "CTGOV"
    CTIS = "CTIS"


class SecondaryIdType(StrEnum):
    NCT = "NCT"
    EU_CT = "EU_CT"
    EUDRACT = "EUDRACT"
    SPONSOR_PROTOCOL = "SPONSOR_PROTOCOL"
    OTHER = "OTHER"


# ── Status (three independent facets; each may be UNKNOWN on its own) ──────
class RecruitingNow(StrEnum):
    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"


class Lifecycle(StrEnum):
    PLANNED = "PLANNED"
    ONGOING = "ONGOING"
    HALTED = "HALTED"  # temporarily halted by sponsor or suspended by an authority
    ENDED = "ENDED"
    UNKNOWN = "UNKNOWN"


class RecruitmentStatus(StrEnum):
    """
    Operations-facing recruitment state, derived from (lifecycle, end_reason).

    A two-value Completed/Ongoing field was requested. It is not implementable without
    lying about a quarter of the corpus: in this database 646 of 2,564 trials (25.2%) are
    neither (PLANNED 187, UNKNOWN 245, TERMINATED_EARLY 147, WITHDRAWN 60, HALTED 7).
    Six states keep the crosswalk total and reversible; ``is_ongoing`` gives the binary
    reading where a caller genuinely needs one.
    """

    NOT_YET_STARTED = "NOT_YET_STARTED"   # lifecycle PLANNED
    ONGOING = "ONGOING"                   # lifecycle ONGOING or HALTED
    COMPLETED = "COMPLETED"               # lifecycle ENDED, end_reason COMPLETED
    TERMINATED = "TERMINATED"             # lifecycle ENDED, end_reason TERMINATED_EARLY
    WITHDRAWN = "WITHDRAWN"               # lifecycle ENDED, end_reason WITHDRAWN — never enrolled
    UNKNOWN = "UNKNOWN"

    @property
    def is_ongoing(self) -> bool:
        return self is RecruitmentStatus.ONGOING


class EndReason(StrEnum):
    COMPLETED = "COMPLETED"
    TERMINATED_EARLY = "TERMINATED_EARLY"
    WITHDRAWN = "WITHDRAWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"  # trial has not ended
    UNKNOWN = "UNKNOWN"


class TerminationCategory(StrEnum):
    """Why a trial ended early — decides whether the end counts against a site."""

    SAFETY = "SAFETY"
    EFFICACY = "EFFICACY"
    BUSINESS_OR_FUNDING = "BUSINESS_OR_FUNDING"
    RECRUITMENT = "RECRUITMENT"
    OTHER = "OTHER"
    NOT_STATED = "NOT_STATED"


# ── Design ─────────────────────────────────────────────────────────────────
class CanonicalPhase(StrEnum):
    EARLY_PHASE1 = "EARLY_PHASE1"
    PHASE1 = "PHASE1"
    PHASE2 = "PHASE2"
    PHASE3 = "PHASE3"
    PHASE4 = "PHASE4"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNKNOWN = "UNKNOWN"


# Members that may not be combined with any other phase in one trial.
EXCLUSIVE_PHASES: frozenset[CanonicalPhase] = frozenset(
    {CanonicalPhase.NOT_APPLICABLE, CanonicalPhase.UNKNOWN}
)

# Canonical ordering used when sorting a trial's phase list.
PHASE_ORDER: tuple[CanonicalPhase, ...] = (
    CanonicalPhase.EARLY_PHASE1,
    CanonicalPhase.PHASE1,
    CanonicalPhase.PHASE2,
    CanonicalPhase.PHASE3,
    CanonicalPhase.PHASE4,
    CanonicalPhase.NOT_APPLICABLE,
    CanonicalPhase.UNKNOWN,
)


class EnrollmentType(StrEnum):
    ACTUAL = "ACTUAL"
    PLANNED = "PLANNED"
    UNKNOWN = "UNKNOWN"


class DatePrecision(StrEnum):
    DAY = "DAY"
    MONTH = "MONTH"
    YEAR = "YEAR"


# ── Sponsors ───────────────────────────────────────────────────────────────
class SponsorClass(StrEnum):
    INDUSTRY = "INDUSTRY"
    ACADEMIC_OR_HOSPITAL = "ACADEMIC_OR_HOSPITAL"
    GOVERNMENT = "GOVERNMENT"
    NETWORK = "NETWORK"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class ClassSource(StrEnum):
    """How a sponsor class was obtained — inferred values are flagged in the UI."""

    REGISTRY = "REGISTRY"
    ALIAS_TABLE = "ALIAS_TABLE"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"


# ── Conditions (open taxonomies only: MeSH canonical, ICD-11 optional) ─────
class MeshMatchTier(StrEnum):
    CTGOV_DERIVED = "CTGOV_DERIVED"
    EXACT_TERM = "EXACT_TERM"
    ENTRY_TERM = "ENTRY_TERM"
    ABBREVIATION = "ABBREVIATION"  # curated abbreviation table, resolved against the MeSH index
    TOKEN_MATCH = "TOKEN_MATCH"
    BRANCH_ONLY = "BRANCH_ONLY"
    NON_DISEASE = "NON_DISEASE"
    UNMAPPED = "UNMAPPED"


#: Tiers sourced from the trial's OWN stated conditions, as opposed to the registry's
#: algorithmically derived browse list. ClinicalTrials.gov publishes
#: ``derivedSection.conditionBrowseModule.meshes`` ("Additional Relevant MeSH Terms"),
#: which is generated from protocol text and routinely includes concepts the trial does
#: not treat — a background mention or an exclusion criterion is enough. Those arrive as
#: ``CTGOV_DERIVED``.
#:
#: They cannot simply be discarded: 3,589 of 3,863 trials in the working corpus (92.9%)
#: carry at least one, and 2,643 (68.4%) carry NOTHING ELSE. Dropping the tier outright
#: would silence two thirds of the corpus. The rule is therefore "prefer stated, fall
#: back to derived" — see ``CanonicalTrial``.
PROTOCOL_STATED_TIERS: frozenset[MeshMatchTier] = frozenset(
    {
        MeshMatchTier.EXACT_TERM,
        MeshMatchTier.ENTRY_TERM,
        MeshMatchTier.ABBREVIATION,
        MeshMatchTier.TOKEN_MATCH,
    }
)


# Tiers that carry a specific MeSH descriptor (as opposed to a branch or nothing).
DESCRIPTOR_TIERS: frozenset[MeshMatchTier] = frozenset(
    {
        MeshMatchTier.CTGOV_DERIVED,
        MeshMatchTier.EXACT_TERM,
        MeshMatchTier.ENTRY_TERM,
        MeshMatchTier.ABBREVIATION,
        MeshMatchTier.TOKEN_MATCH,
    }
)


# ── Locations ──────────────────────────────────────────────────────────────
class LocationClass(StrEnum):
    NAMED = "NAMED"                # real institution + city + country → site scoring
    MASKED = "MASKED"              # no usable name, city + country known → city tables
    COUNTRY_ONLY = "COUNTRY_ONLY"  # country known, no city → country "city not specified"
    UNPLACEABLE = "UNPLACEABLE"    # no country → kept on the trial, excluded from geography


class MaskingReason(StrEnum):
    NONE = "NONE"  # only valid for NAMED locations
    EMPTY_NAME = "EMPTY_NAME"
    SPONSOR_PLACEHOLDER = "SPONSOR_PLACEHOLDER"
    GENERIC_PLACEHOLDER = "GENERIC_PLACEHOLDER"
    PUBLICATION_DEFERRED = "PUBLICATION_DEFERRED"
    NOT_PROVIDED_BY_REGISTRY = "NOT_PROVIDED_BY_REGISTRY"


class GeoPrecision(StrEnum):
    SITE = "SITE"
    CITY = "CITY"
    COUNTRY = "COUNTRY"


class GeoSource(StrEnum):
    REGISTRY = "REGISTRY"    # e.g. ClinicalTrials.gov location geoPoint
    GAZETTEER = "GAZETTEER"  # e.g. GeoNames city / country centroid


# ── Investigators ──────────────────────────────────────────────────────────
class InvestigatorRole(StrEnum):
    PRINCIPAL_INVESTIGATOR = "PRINCIPAL_INVESTIGATOR"   # site-level PI
    SUB_INVESTIGATOR = "SUB_INVESTIGATOR"
    STUDY_DIRECTOR = "STUDY_DIRECTOR"                   # trial-level official (e.g. CT.gov overallOfficials)
    STUDY_CHAIR = "STUDY_CHAIR"
    STUDY_CONTACT = "STUDY_CONTACT"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


# ── Site resolution ────────────────────────────────────────────────────────
class SiteResolution(StrEnum):
    """How a site record was assigned to its canonical site."""

    SELF = "SELF"                      # the canonical record itself
    AUTO_NAME = "AUTO_NAME"            # distinguishing words of one name contained in the other
    AUTO_INSTITUTE = "AUTO_INSTITUTE"  # research institute linked to the hospital on its campus (undoable)
    MANUAL = "MANUAL"                  # approved in the review queue


# ── Data quality ───────────────────────────────────────────────────────────
class MissingReason(StrEnum):
    """Why a value is absent. A missing value is a state, never a zero."""

    NOT_REPORTED = "NOT_REPORTED"
    NOT_NOTIFIED = "NOT_NOTIFIED"                  # CTIS: event not occurred OR not yet entered
    PUBLICATION_DEFERRED = "PUBLICATION_DEFERRED"  # CTIS deferral rules
    NOT_PROVIDED_BY_REGISTRY = "NOT_PROVIDED_BY_REGISTRY"
    PARSE_FAILED = "PARSE_FAILED"
    UNMAPPED = "UNMAPPED"


class ValueStatus(StrEnum):
    OBSERVED = "OBSERVED"
    ESTIMATED = "ESTIMATED"
    MISSING = "MISSING"


class ConfidenceLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


# ── Time window ────────────────────────────────────────────────────────────
class TimeWindowMode(StrEnum):
    HARD = "HARD"    # weight 1 inside the window, 0 outside
    DECAY = "DECAY"  # weight 2^(-age / half_life)
    NONE = "NONE"    # all history up to the anchor date


class TimeBasis(StrEnum):
    START_DATE = "START_DATE"
    PRIMARY_COMPLETION = "PRIMARY_COMPLETION"
    LAST_UPDATE = "LAST_UPDATE"
    ACTIVE_OVERLAP = "ACTIVE_OVERLAP"  # trial period overlaps the window


class UndatedPolicy(StrEnum):
    EXCLUDE = "EXCLUDE"              # undated trials get weight 0 and are flagged
    ALL_TIME_ONLY = "ALL_TIME_ONLY"  # undated trials count only when mode is NONE


# ── Scoring (SMAA) ─────────────────────────────────────────────────────────
class CriterionId(StrEnum):
    C1_ALIGNMENT = "C1_ALIGNMENT"
    C2_VOLUME = "C2_VOLUME"
    C3_COMPLETION = "C3_COMPLETION"
    C4_CITY_COMPETITION = "C4_CITY_COMPETITION"
    C5_SITE_LOAD = "C5_SITE_LOAD"
    C6_SELECTION_MODEL = "C6_SELECTION_MODEL"  # enabled only after Model A passes its gate


class CriterionDirection(StrEnum):
    HIGHER_IS_BETTER = "HIGHER_IS_BETTER"
    LOWER_IS_BETTER = "LOWER_IS_BETTER"


class HardConstraintStatus(StrEnum):
    PASS = "PASS"
    UNVERIFIED = "UNVERIFIED"  # at least one constraint could not be checked

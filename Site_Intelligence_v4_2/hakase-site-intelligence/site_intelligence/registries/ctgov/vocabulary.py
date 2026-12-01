"""ClinicalTrials.gov API v2 enumerations → canonical values."""
from __future__ import annotations

from ...models.enums import CanonicalPhase as P
from ...models.enums import EndReason as E
from ...models.enums import EnrollmentType, SponsorClass
from ...models.enums import Lifecycle as L
from ...models.enums import RecruitingNow as R
from ..base import RegistryVocabulary

# overallStatus and locations[].status share this vocabulary.
STATUS = {
    "NOT_YET_RECRUITING": (R.NO, L.PLANNED, E.NOT_APPLICABLE),
    "RECRUITING": (R.YES, L.ONGOING, E.NOT_APPLICABLE),
    "ENROLLING_BY_INVITATION": (R.YES, L.ONGOING, E.NOT_APPLICABLE),  # still drawing participants
    "ACTIVE_NOT_RECRUITING": (R.NO, L.ONGOING, E.NOT_APPLICABLE),
    "SUSPENDED": (R.NO, L.HALTED, E.NOT_APPLICABLE),
    "TERMINATED": (R.NO, L.ENDED, E.TERMINATED_EARLY),
    "COMPLETED": (R.NO, L.ENDED, E.COMPLETED),
    "WITHDRAWN": (R.NO, L.ENDED, E.WITHDRAWN),
    "UNKNOWN": (R.UNKNOWN, L.UNKNOWN, E.UNKNOWN),  # registry status not verified recently
    # expanded-access records: not trials, carry no recruitment meaning
    "AVAILABLE": (R.UNKNOWN, L.UNKNOWN, E.UNKNOWN),
    "NO_LONGER_AVAILABLE": (R.UNKNOWN, L.UNKNOWN, E.UNKNOWN),
    "TEMPORARILY_NOT_AVAILABLE": (R.UNKNOWN, L.UNKNOWN, E.UNKNOWN),
    "APPROVED_FOR_MARKETING": (R.UNKNOWN, L.UNKNOWN, E.UNKNOWN),
    "WITHHELD": (R.UNKNOWN, L.UNKNOWN, E.UNKNOWN),
}

PHASE = {
    "EARLY_PHASE1": P.EARLY_PHASE1,
    "PHASE1": P.PHASE1,
    "PHASE2": P.PHASE2,
    "PHASE3": P.PHASE3,
    "PHASE4": P.PHASE4,
    "NA": P.NOT_APPLICABLE,
}

ENROLLMENT_TYPE = {
    "ACTUAL": EnrollmentType.ACTUAL,
    "ESTIMATED": EnrollmentType.PLANNED,
    "ANTICIPATED": EnrollmentType.PLANNED,
}

SPONSOR_CLASS = {
    "INDUSTRY": SponsorClass.INDUSTRY,
    "NIH": SponsorClass.GOVERNMENT,
    "FED": SponsorClass.GOVERNMENT,
    "OTHER_GOV": SponsorClass.GOVERNMENT,
    "NETWORK": SponsorClass.NETWORK,
    "INDIV": SponsorClass.OTHER,
    "OTHER": SponsorClass.OTHER,
    "UNKNOWN": SponsorClass.UNKNOWN,
    "AMBIG": SponsorClass.UNKNOWN,
}

CTGOV_VOCABULARY = RegistryVocabulary(
    status=STATUS,
    phase=PHASE,
    enrollment_type=ENROLLMENT_TYPE,
    sponsor_class=SPONSOR_CLASS,
    observational_study_types=frozenset({"OBSERVATIONAL", "EXPANDED_ACCESS"}),
)

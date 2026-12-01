"""
CTIS codes → canonical values.

Status tokens are derived by the extractor from per-country notified events
(START_OF_RECRUITMENT, END_OF_RECRUITMENT, END_OF_TRIAL, EARLY_TERMINATION, …).
Numeric public status codes are a fallback only; the three below were verified
on real records by matching them against those events and the per-country status text:
    2 = authorised, not started · 4 = ongoing, recruiting · 5 = ongoing, recruitment ended · 8 = ended
(the extractor turns verified codes into the state tokens below; others stay CODE_n and are logged)

Phase codes follow the order of CTIS's trial-phase options. Codes 1, 4 and 9
were verified on real records; the others are inferred from that order and
should be confirmed against the portal on a sample.
"""
from __future__ import annotations

from ...models.enums import CanonicalPhase as P
from ...models.enums import EndReason as E
from ...models.enums import EnrollmentType, SponsorClass
from ...models.enums import Lifecycle as L
from ...models.enums import RecruitingNow as R
from ..base import RegistryVocabulary

STATUS = {
    "RECRUITING": (R.YES, L.ONGOING, E.NOT_APPLICABLE),
    "STARTED": (R.NO, L.ONGOING, E.NOT_APPLICABLE),            # trial started, recruitment not (yet) notified
    "RECRUITMENT_ENDED": (R.NO, L.ONGOING, E.NOT_APPLICABLE),
    "HALTED": (R.NO, L.HALTED, E.NOT_APPLICABLE),
    "AUTHORISED": (R.NO, L.PLANNED, E.NOT_APPLICABLE),        # no events notified yet
    "ENDED": (R.NO, L.ENDED, E.COMPLETED),
    "EARLY_TERMINATION": (R.NO, L.ENDED, E.TERMINATED_EARLY),
    # numeric public status codes (fallback when a country has no events) — verified
    "CODE_2": (R.NO, L.PLANNED, E.NOT_APPLICABLE),
    "CODE_4": (R.YES, L.ONGOING, E.NOT_APPLICABLE),
    "CODE_5": (R.NO, L.ONGOING, E.NOT_APPLICABLE),
    "CODE_8": (R.NO, L.ENDED, E.UNKNOWN),
}

VERIFIED_PHASE_CODES = frozenset({"1", "4", "9"})
PHASE = {
    "1": P.PHASE1,                  # Human pharmacology (Phase I) – first administration to humans  [verified]
    "2": P.PHASE1,                  # Human pharmacology (Phase I) – bioequivalence study
    "3": P.PHASE1,                  # Human pharmacology (Phase I) – other
    "4": P.PHASE2,                  # Therapeutic exploratory (Phase II)  [verified]
    "5": P.PHASE3,                  # Therapeutic confirmatory (Phase III)
    "6": P.PHASE4,                  # Therapeutic use (Phase IV)
    "7": (P.PHASE1, P.PHASE2),      # Phase I and II (integrated) – first administration to humans
    "8": (P.PHASE1, P.PHASE2),      # Phase I and II (integrated) – bioequivalence study
    "9": (P.PHASE1, P.PHASE2),      # Phase I and II (integrated) – other  [verified]
    "10": (P.PHASE2, P.PHASE3),     # Phase II and III (integrated)
    "11": (P.PHASE3, P.PHASE4),     # Phase III and IV (integrated)
}

ENROLLMENT_TYPE = {"PLANNED": EnrollmentType.PLANNED}

SPONSOR_CLASS = {
    "COMMERCIAL": SponsorClass.INDUSTRY,
    "HOSPITAL/CLINIC/OTHER HEALTH CARE FACILITY": SponsorClass.ACADEMIC_OR_HOSPITAL,
    "EDUCATIONAL INSTITUTION": SponsorClass.ACADEMIC_OR_HOSPITAL,
    "HEALTH CARE": SponsorClass.ACADEMIC_OR_HOSPITAL,
    "NON_COMMERCIAL": SponsorClass.OTHER,
}

CTIS_VOCABULARY = RegistryVocabulary(
    status=STATUS,
    phase=PHASE,
    enrollment_type=ENROLLMENT_TYPE,
    sponsor_class=SPONSOR_CLASS,
    observational_study_types=frozenset(),  # CTIS registers interventional trials only
)

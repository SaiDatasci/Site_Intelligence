"""
Classify free-text termination reasons (ClinicalTrials.gov ``whyStopped``,
CTIS early-termination reasons).

PATCHED 2026-10-28.  Two defects fixed against the shipped version:

  F7  Unsafe default.  ``OTHER`` and ``NOT_STATED`` were members of
      ``ATTRIBUTABLE_TERMINATIONS``, so any reason the regexes did not recognise was
      charged to the site.  Measured on all 2,297 terminated industry interventional
      trials on CT.gov with 2021+ start dates: 826 terminations were charged to sites,
      of which the OTHER bucket alone holds 480 — and 204 of those 480 (42%) name a
      sponsor or programme cause the BUSINESS_OR_FUNDING pattern missed
      ("Decision Sponsor", "Sponsor ceased operations", "Study terminated by sponsor",
      "Development project was discontinued").  At least 25% of the "site-attributable"
      evidence was misattributed.  Unrecognised text is now ``NOT_STATED`` and
      NOT attributable: absence of a stated reason is not evidence against a site.

  F8  Missing sponsor patterns.  BUSINESS_OR_FUNDING now also matches the phrasings
      above, plus supply/formulation/programme-discontinuation language.

  Note on OTHER vs NOT_STATED: a reason that is PRESENT but unrecognised stays ``OTHER``;
  only absent text is ``NOT_STATED``.  An earlier draft of this patch collapsed both to
  ``NOT_STATED``, which destroyed a real distinction (and broke
  ``test_ctgov.py::test_termination["PI left the institution"]``).  Neither category is
  attributable — that exclusion belongs in ``rollups.ATTRIBUTABLE_TERMINATIONS``, not here.

Priority when several apply: SAFETY > EFFICACY > RECRUITMENT > BUSINESS_OR_FUNDING.

NOTE (not fixable by regex).  A recruitment termination is a TRIAL-level event shared by
every participating site, not a site-level Bernoulli outcome.  Charging it in full to all
sites on the trial over-penalises sites that recruited well on a trial that failed
elsewhere.  ``rollups.ATTRIBUTION`` offers ``SPLIT`` (each site carries 1/m of the
failure, m = named sites on the trial) as a pragmatic correction; the rigorous treatment
is a hierarchical logistic model with a trial-level random effect, which belongs in a
model layer rather than a classifier.
"""
from __future__ import annotations

import re

from ..models.enums import TerminationCategory

_RULES: tuple[tuple[TerminationCategory, re.Pattern[str]], ...] = (
    (TerminationCategory.SAFETY, re.compile(
        r"\b(safety|adverse|toxicit|side[- ]effect|death|fatal|serious|harm|risk[- ]benefit"
        r"|liver injury|hepatotox|dili)", re.I)),
    (TerminationCategory.EFFICACY, re.compile(
        r"\b(efficac|futil|lack of (effect|benefit|response)|ineffect|no (benefit|effect)|interim analys"
        r"|primary endpoint|did not meet|goals not met|therapeutic index|not informative)", re.I)),
    (TerminationCategory.RECRUITMENT, re.compile(
        r"(recru|enrol|accru|\bslow\b|participant (availab|number)|patient availab"
        r"|insufficient (patient|subject|number)|lack of (patient|subject|participant)|low (inclusion|accrual))",
        re.I)),
    (TerminationCategory.BUSINESS_OR_FUNDING, re.compile(
        r"\b(fund|financ|budget|business|strateg|commercial|portfolio|sponsor|company decision"
        r"|priorit|acquisition|merger|resourc|drug supply|supply|manufactur|formulation"
        r"|discontinu|ceased|terminated by|development (project|program)|pipeline|program revaluation"
        r"|re-?evaluation)", re.I)),
)


def classify_termination(text: str | None) -> TerminationCategory:
    if text is None or not text.strip():
        return TerminationCategory.NOT_STATED
    for category, pattern in _RULES:
        if pattern.search(text):
            return category
    return TerminationCategory.OTHER          # recognised-but-unclassified; NOT attributable (see rollups)

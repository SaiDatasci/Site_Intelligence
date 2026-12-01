"""
Initiation gate — does a canonical trial count as EXPERIENCE at a site?

NEW MODULE.  Revised 2026-10-28 against the real ``models/enums.py``:
``WITHDRAWN`` is an :class:`EndReason`, NOT a :class:`Lifecycle` member.  The first
draft of this module tested it as a lifecycle, so the withdrawn branch never fired and
544 withdrawn trials kept leaking through.  ``Lifecycle`` is
{PLANNED, ONGOING, HALTED, ENDED, UNKNOWN}.

``TimeWindow.weight`` ALREADY returns 0.0 for any event dated after ``anchor_date``, so
future-dated starts (404 trials in the reference corpus) are not the leak.  The leak is
trials that never opened but carry a PAST start date — measured on all 35,582 industry
interventional CT.gov trials with 2021+ start dates, against a 5-year HARD window
anchored 2026-10-28:

    lifecycle PLANNED, start inside the window       1,509 trials
    end_reason WITHDRAWN, start inside the window      544 trials
    union                                            2,053 trials  (5,539 location rows)
      of which carry an ESTIMATED start date         1,841

14.9% of all trials (5,318) carry an ESTIMATED rather than ACTUAL start date and 2,824
of those are already in the past.  The flag is not ingested at all — ``trial`` has
``start_precision`` (DAY/MONTH/YEAR) but no ``start_date_type``.  Migration 0006 adds it.

The symmetric error is at the other end and corrupts C4/C5.  Of 8,458 RECRUITING trials:
1,056 (12.5%) have a primary completion date already past and 1,569 (18.6%) have had no
registry update in over 12 months — 1,232 (14.6%) on either test.  A further 3,116 trials
carry CT.gov's UNKNOWN staleness flag.  "Recruiting" is a claim with an age.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from ..models.enums import EndReason, Lifecycle

#: Lifecycles that mean the trial actually opened.
INITIATED_LIFECYCLES = frozenset({Lifecycle.ONGOING, Lifecycle.HALTED, Lifecycle.ENDED})
#: A PLANNED trial has not opened, whatever its start date says.
NEVER_INITIATED_LIFECYCLES = frozenset({Lifecycle.PLANNED})
#: An approved-but-withdrawn trial never enrolled a patient.  This is an EndReason.
NEVER_INITIATED_END_REASONS = frozenset({EndReason.WITHDRAWN})

STALE_RECRUITING_MONTHS = 18


def _value(raw) -> str:
    return str(getattr(raw, "value", raw) or "").upper()


@dataclass(frozen=True)
class InitiationVerdict:
    counts_as_experience: bool
    reason: str


def initiation_verdict(trial, as_of: date) -> InitiationVerdict:
    """
    Whether ``trial`` may contribute to C1 (alignment) and C2 (volume) as of ``as_of``.

    Status first, date second.  ``Lifecycle.UNKNOWN`` is NOT treated as initiated: an
    unknown lifecycle with an estimated start date is exactly the ambiguous case this
    gate exists to catch, and the conservative reading is to withhold credit.
    """
    lifecycle = _value(getattr(trial, "lifecycle", None))
    end_reason = _value(getattr(trial, "end_reason", None))
    if lifecycle in {m.value for m in NEVER_INITIATED_LIFECYCLES}:
        return InitiationVerdict(False, "lifecycle PLANNED — not opened")
    if end_reason in {m.value for m in NEVER_INITIATED_END_REASONS}:
        return InitiationVerdict(False, "end reason WITHDRAWN — never enrolled")
    start = getattr(trial, "start", None)
    if start is None:
        return InitiationVerdict(False, "no start date on record")
    if start.period_start > as_of:
        # TimeWindow.weight already zeroes this; kept so the gate is correct standalone.
        return InitiationVerdict(False, "start date is after the anchor date")
    kind = _value(getattr(trial, "start_date_type", None))
    if kind == "ESTIMATED" and lifecycle not in {m.value for m in INITIATED_LIFECYCLES}:
        return InitiationVerdict(False, "start date is an uncorrected estimate and status is not initiated")
    if lifecycle not in {m.value for m in INITIATED_LIFECYCLES}:
        return InitiationVerdict(False, f"lifecycle {lifecycle or 'missing'} does not confirm initiation")
    return InitiationVerdict(True, "initiated")


def recruiting_is_verifiable(trial, as_of: date, months: int = STALE_RECRUITING_MONTHS) -> bool:
    """
    Whether a 'recruiting' claim is fresh enough to count toward C4 (competition) and
    C5 (load).  A claim whose primary completion date has passed, or that has not been
    updated in ``months``, is not evidence of current activity.
    """
    pcd = getattr(trial, "primary_completion", None)
    if pcd is not None and pcd.period_end < as_of:
        return False
    updated = getattr(trial, "last_updated", None)
    if not updated:
        return False
    try:
        stamp = date.fromisoformat(str(updated)[:10])
    except ValueError:
        return False
    return stamp >= as_of - timedelta(days=int(months * 30.44))

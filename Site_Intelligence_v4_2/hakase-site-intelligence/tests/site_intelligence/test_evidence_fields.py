"""
Evidence-tab fields: the recruitment-status crosswalk and the posted-results
participant count. Every case here fails before the feature was added.
"""
from __future__ import annotations

import pytest

from site_intelligence.models.enums import EndReason, Lifecycle, RecruitmentStatus
from site_intelligence.models.trial_record import StatusFacets
from site_intelligence.registries.ctgov.extractor import (
    _completed_participants,
    _completed_period_count,
)


# ── crosswalk ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("lifecycle", "end_reason", "expected"),
    [
        (Lifecycle.PLANNED, EndReason.NOT_APPLICABLE, RecruitmentStatus.NOT_YET_STARTED),
        (Lifecycle.ONGOING, EndReason.NOT_APPLICABLE, RecruitmentStatus.ONGOING),
        (Lifecycle.HALTED, EndReason.NOT_APPLICABLE, RecruitmentStatus.ONGOING),
        (Lifecycle.ENDED, EndReason.COMPLETED, RecruitmentStatus.COMPLETED),
        (Lifecycle.ENDED, EndReason.TERMINATED_EARLY, RecruitmentStatus.TERMINATED),
        (Lifecycle.ENDED, EndReason.WITHDRAWN, RecruitmentStatus.WITHDRAWN),
        (Lifecycle.UNKNOWN, EndReason.UNKNOWN, RecruitmentStatus.UNKNOWN),
    ],
)
def test_recruitment_status_crosswalk(lifecycle, end_reason, expected):
    assert StatusFacets(lifecycle=lifecycle, end_reason=end_reason).recruitment_status is expected


def test_crosswalk_is_total_over_every_valid_facet_pair():
    """No (lifecycle, end_reason) the model accepts may fall through to a KeyError."""
    seen = set()
    for lifecycle in Lifecycle:
        for end_reason in EndReason:
            try:
                facets = StatusFacets(lifecycle=lifecycle, end_reason=end_reason)
            except ValueError:
                continue  # the model itself rejects the combination
            seen.add(facets.recruitment_status)
    assert seen  # at least some combinations are valid
    assert all(isinstance(s, RecruitmentStatus) for s in seen)


def test_terminated_and_withdrawn_are_not_collapsed_into_completed():
    """The requested two-state field would mislabel these; the six-state one does not."""
    terminated = StatusFacets(lifecycle=Lifecycle.ENDED, end_reason=EndReason.TERMINATED_EARLY)
    withdrawn = StatusFacets(lifecycle=Lifecycle.ENDED, end_reason=EndReason.WITHDRAWN)
    assert terminated.recruitment_status is not RecruitmentStatus.COMPLETED
    assert withdrawn.recruitment_status is not RecruitmentStatus.COMPLETED
    assert not terminated.recruitment_status.is_ongoing
    assert StatusFacets(lifecycle=Lifecycle.ONGOING).recruitment_status.is_ongoing


# ── participant flow ─────────────────────────────────────────────────────────
def _flow(periods):
    return {"resultsSection": {"participantFlowModule": {"periods": periods}}}


def _period(title, started, completed):
    return {
        "title": title,
        "milestones": [
            {"type": "STARTED", "achievements": [{"groupId": "FG000", "numSubjects": str(started)}]},
            {"type": "COMPLETED", "achievements": [{"groupId": "FG000", "numSubjects": str(completed)}]},
        ],
    }


def test_no_results_section_yields_none():
    assert _completed_participants({"protocolSection": {}}) is None
    assert _completed_period_count({"protocolSection": {}}) is None


def test_single_period_sums_arms():
    payload = _flow([{
        "title": "Overall Study",
        "milestones": [{"type": "COMPLETED", "achievements": [
            {"groupId": "FG000", "numSubjects": "135"},
            {"groupId": "FG001", "numSubjects": "128"},
        ]}],
    }])
    assert _completed_participants(payload) == "263"
    assert _completed_period_count(payload) == "1"


def test_multi_period_takes_the_first_not_the_last():
    """
    NCT01224106's real shape: a double-blind phase then an open-label extension only
    154 of the 552 completers entered. The last period's 104 is not how many finished
    the trial, so the first period is authoritative and the period count flags it.
    """
    payload = _flow([_period("Double-Blind Treatment Phase", 797, 552),
                     _period("Open-Label Extension (OLE) Phase", 154, 104)])
    assert _completed_participants(payload) == "552"
    assert _completed_period_count(payload) == "2"


def test_non_numeric_and_empty_subject_counts_are_skipped():
    payload = _flow([{"title": "Overall Study", "milestones": [
        {"type": "COMPLETED", "achievements": [
            {"groupId": "FG000", "numSubjects": ""},
            {"groupId": "FG001", "numSubjects": "n/a"},
            {"groupId": "FG002", "numSubjects": "12"},
        ]},
    ]}])
    assert _completed_participants(payload) == "12"


def test_milestone_with_no_usable_counts_yields_none():
    payload = _flow([{"title": "Overall Study", "milestones": [
        {"type": "COMPLETED", "achievements": [{"groupId": "FG000", "numSubjects": ""}]},
    ]}])
    assert _completed_participants(payload) is None


def test_custom_milestone_types_are_ignored():
    """Real payloads carry sponsor-defined milestones such as "Treated"."""
    payload = _flow([{"title": "Overall Study", "milestones": [
        {"type": "Treated", "achievements": [{"groupId": "FG000", "numSubjects": "999"}]},
        {"type": "COMPLETED", "achievements": [{"groupId": "FG000", "numSubjects": "135"}]},
    ]}])
    assert _completed_participants(payload) == "135"


def test_empty_periods_list_yields_none():
    assert _completed_participants(_flow([])) is None
    assert _completed_period_count(_flow([])) is None


def test_a_posted_zero_is_preserved_and_not_confused_with_absent():
    """
    18 trials in the shipped database post COMPLETED = 0 — 17 terminated and one ONGOING
    study (NCT05738486) that posted interim results with no completers in period 1. Zero means "results posted, nobody finished"; None means "no results
    section". Collapsing them would read as a retention failure on trials that never
    reported, and as "no data" on trials that reported a real zero.
    """
    posted_zero = _flow([{"title": "Overall Study", "milestones": [
        {"type": "STARTED", "achievements": [{"groupId": "FG000", "numSubjects": "2"},
                                             {"groupId": "FG001", "numSubjects": "2"}]},
        {"type": "COMPLETED", "achievements": [{"groupId": "FG000", "numSubjects": "0"},
                                               {"groupId": "FG001", "numSubjects": "0"}]},
    ]}])
    assert _completed_participants(posted_zero) == "0"
    assert _completed_participants({"protocolSection": {}}) is None

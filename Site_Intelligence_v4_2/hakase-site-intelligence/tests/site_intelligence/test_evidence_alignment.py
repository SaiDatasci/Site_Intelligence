"""A site's evidence list must say which trials are on-indication.

The list is the site's trial RECORD, not its on-indication trials, because C2 scores general
clinical volume. Tulane University under a Diabetes Mellitus query is the reference case:
`indicationTrials = 1`, and the evidence list correctly carries six trials — one diabetes
study plus bladder-cancer, head-and-neck-cancer and Alzheimer's work. Without a flag the UI
renders one undifferentiated list and those five read as matching failures.

`aligned` is a property of (trial, query), not of the site, so it is stamped once per
canonical trial and shared by every site that cites it.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from test_api import READER, client, world  # noqa: F401  — fixtures + reader key, as test_ctis does

BODY = {"conditionText": "cancer", "countries": ["ES"], "shortlistSize": 3, "evidenceLimit": 10,
        "timeWindow": {"anchorDate": "2026-10-26"}}


def _evidence(client: TestClient) -> list[dict]:
    response = client.post("/v1/recommendations", json=BODY, headers=READER)
    assert response.status_code == 200, response.text
    return [t for s in response.json()["sites"] for t in s["evidence"]]


def test_every_evidence_row_declares_alignment(client: TestClient) -> None:
    rows = _evidence(client)
    assert rows, "fixture produced no evidence to check"
    assert all(isinstance(t["aligned"], bool) for t in rows)


def test_aligned_count_never_exceeds_the_reported_indication_trials(client: TestClient) -> None:
    """The badge and the grid counter must tell the same story."""
    body = client.post("/v1/recommendations", json=BODY, headers=READER).json()
    for site in body["sites"]:
        aligned = sum(1 for t in site["evidence"] if t["aligned"])
        assert aligned <= site["indicationTrials"], site["site"]["name"]


def test_aligned_rows_are_ordered_first(client: TestClient) -> None:
    """`_evidence_ids` sorts indication trials first; the order must survive serialisation."""
    for site in client.post("/v1/recommendations", json=BODY, headers=READER).json()["sites"]:
        flags = [t["aligned"] for t in site["evidence"]]
        assert flags == sorted(flags, reverse=True), flags


def test_the_same_trial_carries_the_same_flag_everywhere(client: TestClient) -> None:
    """Alignment is trial-level; two sites citing one trial must not disagree."""
    seen: dict[str, bool] = {}
    for trial in _evidence(client):
        key = trial["trialUid"]
        assert seen.setdefault(key, trial["aligned"]) == trial["aligned"], key


def test_area_evidence_is_flagged_too(client: TestClient) -> None:
    response = client.post("/v1/areas", json=BODY, headers=READER)
    if response.status_code == 404:
        pytest.skip("areas endpoint not mounted in this fixture")
    assert response.status_code == 200, response.text
    rows = [t for a in response.json() for t in a.get("evidence", [])]
    assert all(isinstance(t["aligned"], bool) for t in rows) if rows else True

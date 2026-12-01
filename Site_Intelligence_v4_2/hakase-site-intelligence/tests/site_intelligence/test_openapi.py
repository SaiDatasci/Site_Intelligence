"""The contracts must produce a valid OpenAPI schema with camelCase field names."""
from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from site_intelligence.delivery import (  # noqa: E402
    ErrorResponse,
    MapFeatureCollection,
    RecommendRequest,
    RecommendResponse,
    TrialDetailResponse,
    to_trial_detail,
)


@pytest.fixture
def app(ctis_trial):
    app = fastapi.FastAPI()

    @app.post("/api/site-intelligence/recommend", response_model=RecommendResponse,
              responses={422: {"model": ErrorResponse}})
    def recommend(body: RecommendRequest) -> RecommendResponse:  # pragma: no cover - schema only
        raise NotImplementedError

    @app.get("/api/site-intelligence/map", response_model=MapFeatureCollection)
    def map_(run_id: str) -> MapFeatureCollection:
        return MapFeatureCollection(run_id=run_id)

    @app.get("/api/site-intelligence/trials/{trial_uid}", response_model=TrialDetailResponse)
    def trial(trial_uid: str) -> TrialDetailResponse:
        return to_trial_detail(ctis_trial)

    return app


def test_openapi_schema_uses_camel_case(app):
    schema = app.openapi()
    components = schema["components"]["schemas"]
    request_props = components["RecommendRequest"]["properties"]
    assert {"conditionText", "shortlistSize", "timeWindow", "weightConstraints"} <= set(request_props)
    assert "shortlistSize" in components["RecommendRequest"]["required"]
    assert "topKAcceptability" in components["SmaaSummary"]["properties"]


def test_responses_serialise_by_alias(app):
    client = TestClient(app)
    body = client.get("/api/site-intelligence/trials/CTIS:2024-516010-38-00").json()
    assert body["trial"]["trialUid"] == "CTIS:2024-516010-38-00"
    assert body["locationSummary"] == {"named": 4, "masked": 0, "countryOnly": 0, "unplaceable": 0}
    geo = client.get("/api/site-intelligence/map", params={"run_id": "r1"}).json()
    assert geo == {"type": "FeatureCollection", "runId": "r1", "features": []}

"""Step 9 — HTTP API: auth, every endpoint, caching, errors and OpenAPI, on the real CT.gov + CTIS fixtures."""
from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient
from test_ctgov import CTGOV_DIR, FakeTransport  # noqa: E402
from test_ctis import CTIS_DIR, FakeCtisTransport  # noqa: E402

from site_intelligence.acquisition import CtgovClient
from site_intelligence.acquisition.ctis_client import CtisClient
from site_intelligence.api import create_app
from site_intelligence.config import ApiSettings, load_settings
from site_intelligence.ingestion import IngestionPipeline
from site_intelligence.normalization.terminology import MeshIndex, MeshMatcher, iter_descriptors
from site_intelligence.registries.ctgov import CtgovAdapter
from site_intelligence.registries.ctis import CtisAdapter
from site_intelligence.storage import SqliteTrialRepository

READER, ADMIN = {"X-API-Key": "reader-1"}, {"Authorization": "Bearer admin-1"}
BODY = {"conditionText": "cancer", "countries": ["ES"], "shortlistSize": 3, "evidenceLimit": 3,
        "timeWindow": {"anchorDate": "2026-10-26"}}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("api")
    index = MeshIndex.build(iter_descriptors(CTGOV_DIR.parent / "desc_sample.xml"), mesh_version="2026")
    index_path = index.save(root / "mesh_index_2026.json.gz")
    repo = SqliteTrialRepository(root / "si.sqlite3")
    matcher = MeshMatcher(index)
    ctgov = CtgovAdapter(CtgovClient(FakeTransport()))
    IngestionPipeline(repo, ctgov, matcher=matcher).run(ctgov.from_files(CTGOV_DIR))
    ctis = CtisAdapter(CtisClient(FakeCtisTransport()))
    IngestionPipeline(repo, ctis, matcher=matcher).run(ctis.from_files(CTIS_DIR))
    return repo, index_path


def make_client(world, **api) -> TestClient:
    repo, index_path = world
    settings = dataclasses.replace(load_settings(), api=ApiSettings(
        api_keys=frozenset({"reader-1"}), admin_keys=frozenset({"admin-1"}),
        cors_origins=("http://localhost:5173",), **api))
    return TestClient(create_app(settings, repo, index_path))


@pytest.fixture(scope="module")
def client(world):
    return make_client(world)


# ── auth ───────────────────────────────────────────────────────────────────
class TestAuth:
    def test_health_is_open_everything_else_needs_a_key(self, client):
        assert client.get("/health").json()["status"] == "ok"
        response = client.get("/v1/meta")
        assert response.status_code == 401 and response.json()["code"] == "unauthorized"
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert client.get("/v1/meta", headers={"X-API-Key": "wrong"}).status_code == 401
        assert client.get("/v1/meta", headers=READER).status_code == 200
        assert client.get("/v1/meta", headers=ADMIN).status_code == 200  # admin keys can read

    def test_admin_needs_an_admin_key(self, client):
        assert client.get("/v1/admin/site-review", headers=READER).status_code == 403
        assert client.get("/v1/admin/site-review").status_code == 401
        assert client.get("/v1/admin/site-review", headers=ADMIN).status_code == 200

    def test_closed_by_default_without_keys(self, world):
        repo, index_path = world
        settings = dataclasses.replace(load_settings(), api=ApiSettings())
        closed = TestClient(create_app(settings, repo, index_path))
        assert closed.get("/v1/meta").status_code == 401
        open_dev = TestClient(create_app(dataclasses.replace(settings, api=ApiSettings(allow_anonymous=True)),
                                         repo, index_path))
        assert open_dev.get("/v1/meta").status_code == 200

    def test_cors_for_the_react_dev_server(self, client):
        response = client.options("/v1/meta", headers={"Origin": "http://localhost:5173",
                                                       "Access-Control-Request-Method": "GET"})
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


# ── endpoints ──────────────────────────────────────────────────────────────
class TestEndpoints:
    def test_meta(self, client):
        meta = client.get("/v1/meta", headers=READER).json()
        assert meta["counts"]["registrations"] == 8 and meta["counts"]["canonicalTrials"] == 6
        assert meta["meshVersion"] == "2026" and "National Library of Medicine" in meta["meshAttribution"]
        assert {r["registry"]: r["trials"] for r in meta["registries"]} == {"CTGOV": 5, "CTIS": 3}

    def test_condition_search(self, client):
        options = client.get("/v1/conditions/search", params={"q": "ovarian cancer"}, headers=READER).json()["options"]
        assert options[0]["meshUi"] == "D010051" and options[0]["matchTier"] == "ENTRY_TERM"
        assert options[0]["storedTrials"] == 1
        prefix = client.get("/v1/conditions/search", params={"q": "neopl"}, headers=READER).json()["options"]
        assert "D009369" in [o["meshUi"] for o in prefix]
        assert client.get("/v1/conditions/search", params={"q": "x"}, headers=READER).status_code == 422

    def test_recommendation_cache_and_map(self, client):
        first = client.post("/v1/recommendations", params={"limit": 5}, json=BODY, headers=READER)
        second = client.post("/v1/recommendations", params={"limit": 5}, json=BODY, headers=READER)
        assert first.status_code == 200 and (first.headers["X-Cache"], second.headers["X-Cache"]) == ("MISS", "HIT")
        data = first.json()
        assert data["run"]["runId"] == second.json()["run"]["runId"] == first.headers["X-Run-Id"]
        assert len(data["sites"]) == 5 and data["areas"]
        site = data["sites"][0]
        assert site["smaa"]["topK"] == 3 and 0 < site["smaa"]["topKAcceptability"] <= 1
        assert site["evidence"] and len(site["evidence"]) <= 3
        assert {c["criterionId"] for c in site["criteria"]} >= {"C1_ALIGNMENT", "C3_COMPLETION"}

        geo = client.get(f"/v1/recommendations/{data['run']['runId']}/map", headers=READER).json()
        assert geo["type"] == "FeatureCollection" and geo["runId"] == data["run"]["runId"]
        lon, lat = geo["features"][0]["geometry"]["coordinates"]
        assert -10 < lon < 5 and 35 < lat < 45  # Spain, in RFC 7946 [lon, lat] order
        assert client.get("/v1/recommendations/run_unknown/map", headers=READER).json()["code"] == "run_not_found"

    def test_explicit_mesh_and_preferences(self, client):
        body = {**BODY, "meshUis": ["D009369"], "weightConstraints": [
            {"moreImportant": "C1_ALIGNMENT", "lessImportant": "C5_SITE_LOAD"}]}
        data = client.post("/v1/recommendations", json=body, headers=READER).json()
        assert data["run"]["weightConstraints"][0]["moreImportant"] == "C1_ALIGNMENT"

    def test_cache_invalidates_when_data_changes(self, world):
        client = make_client(world)
        run_a = client.post("/v1/recommendations", json=BODY, headers=READER).json()["run"]["runId"]
        repo, _ = world
        repo.record_site_decision("ES|madrid", "a key", "b key", "REJECT", name_a="A", name_b="B")
        response = client.post("/v1/recommendations", json=BODY, headers=READER)
        assert response.headers["X-Cache"] == "MISS" and response.json()["run"]["runId"] != run_a

    def test_areas(self, client):
        areas = client.post("/v1/areas", params={"limit": 3, "sort": "competition"}, json=BODY, headers=READER).json()
        assert 1 <= len(areas) <= 3
        assert all(a["countryIso"] == "ES" for a in areas)
        competing = [a["summary"]["competingTrials"] for a in areas]
        assert competing == sorted(competing, reverse=True)

    def test_trial_lookup_by_any_identifier(self, client):
        by_eu = client.get("/v1/trials/2023-510525-15-00", headers=READER).json()
        assert by_eu["trial"]["trialUid"] == "CTIS:2023-510525-15-00"
        assert client.get("/v1/trials/NCT06388941", headers=READER).json()["trial"]["registry"] == "CTGOV"
        assert client.get("/v1/trials/CTGOV:NCT06388941", headers=READER).status_code == 200
        assert client.get("/v1/trials/NCT99999999", headers=READER).json()["code"] == "not_found"
        assert client.get("/v1/trials/nonsense", headers=READER).json()["code"] == "invalid_trial_reference"

    def test_site_profile(self, client):
        site_id = client.post("/v1/recommendations", json=BODY, headers=READER).json()["sites"][0]["siteId"]
        profile = client.get(f"/v1/sites/{site_id}", params={"limit": 1}, headers=READER).json()
        assert profile["siteId"] == site_id and profile["variants"] and profile["trialsTotal"] >= 1
        assert len(profile["trials"]) == 1
        assert client.get("/v1/sites/site_0000000000000000", headers=READER).status_code == 404


# ── admin ──────────────────────────────────────────────────────────────────
def test_site_decision_round_trip(world):
    client = make_client(world)
    repo, _ = world
    rows = [r for r in repo.site_rows() if r.city_key == "ES|madrid"][:2]
    response = client.post("/v1/admin/site-decisions", headers=ADMIN, json={
        "siteA": rows[0].site_id, "siteB": rows[1].site_id, "decision": "APPROVE", "note": "test"})
    assert response.status_code == 200 and response.json()["merged"] is True
    undo = client.post("/v1/admin/site-decisions", headers=ADMIN, json={
        "siteA": rows[0].site_id, "siteB": rows[1].site_id, "decision": "REJECT"})
    assert undo.json()["merged"] is False
    other_city = next(r for r in repo.site_rows() if r.city_key != "ES|madrid")
    bad = client.post("/v1/admin/site-decisions", headers=ADMIN, json={
        "siteA": rows[0].site_id, "siteB": other_city.site_id, "decision": "APPROVE"})
    assert bad.status_code == 422 and bad.json()["code"] == "different_cities"


# ── errors and contract ────────────────────────────────────────────────────
class TestErrorsAndContract:
    def test_validation_errors_use_the_error_contract(self, client):
        response = client.post("/v1/recommendations", json={"conditionText": "x", "shortlistSize": 0}, headers=READER)
        assert response.status_code == 422 and response.json()["code"] == "validation_error"
        assert "shortlistSize" in response.json()["details"]
        cyclic = {**BODY, "weightConstraints": [{"moreImportant": "C1_ALIGNMENT", "lessImportant": "C2_VOLUME"},
                                                {"moreImportant": "C2_VOLUME", "lessImportant": "C1_ALIGNMENT"}]}
        assert client.post("/v1/recommendations", json=cyclic, headers=READER).status_code == 422

    def test_unrecognised_condition_and_limits(self, client):
        unknown = client.post("/v1/recommendations", json={**BODY, "conditionText": "zzqx wobble"}, headers=READER)
        assert unknown.status_code == 422 and unknown.json()["code"] == "condition_not_recognised"
        too_many = client.post("/v1/recommendations", params={"limit": 10_000}, json=BODY, headers=READER)
        assert too_many.json()["code"] == "limit_too_large"

    def test_request_id_and_timing_headers(self, client):
        response = client.get("/health", headers={"X-Request-ID": "trace-42"})
        assert response.headers["X-Request-ID"] == "trace-42" and "X-Response-Time-ms" in response.headers

    def test_openapi_is_camel_case_and_complete(self, client):
        spec = client.get("/openapi.json").json()
        expected = {"/v1/recommendations", "/v1/conditions/search", "/v1/sites/{site_id}", "/v1/trials/{trial_ref}",
                    "/v1/recommendations/{run_id}/map", "/v1/areas", "/v1/admin/site-review", "/health"}
        assert expected <= set(spec["paths"])
        schema = spec["components"]["schemas"]["RecommendRequest"]["properties"]
        assert "conditionText" in schema and "condition_text" not in schema
        assert "/meta" not in spec["paths"]  # only /health is served at the root

    def test_mesh_index_missing_is_503(self, world, tmp_path):
        repo, _ = world
        settings = dataclasses.replace(load_settings(), mesh_index_dir=tmp_path,
                                       api=ApiSettings(api_keys=frozenset({"reader-1"})))
        no_index = TestClient(create_app(settings, repo))
        response = no_index.get("/v1/conditions/search", params={"q": "cancer"}, headers=READER)
        assert response.status_code == 503 and response.json()["code"] == "mesh_index_unavailable"


def test_serve_refuses_without_keys(monkeypatch, tmp_path, capsys):
    from site_intelligence.api.server import main as serve
    from site_intelligence.storage import connect, migrate

    db = tmp_path / "s.sqlite3"
    conn = connect(db)
    migrate(conn)
    conn.close()
    for var in ("SITE_INTEL_API_KEYS", "SITE_INTEL_ADMIN_KEYS", "SITE_INTEL_ALLOW_ANONYMOUS", "SITE_INTEL_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SITE_INTEL_DB", str(db))
    monkeypatch.chdir(tmp_path)
    assert serve([]) == 2 and "SITE_INTEL_API_KEYS" in capsys.readouterr().err
    monkeypatch.setenv("SITE_INTEL_DB", str(tmp_path / "missing.sqlite3"))
    assert serve([]) == 2 and "db init" in capsys.readouterr().err


def test_openapi_documents_the_real_error_shape(client):
    """Errors are ErrorResponse everywhere — the schema must not advertise FastAPI's default 422 body."""
    spec = client.get("/openapi.json").json()
    assert "HTTPValidationError" not in spec["components"]["schemas"]
    for path, ops in spec["paths"].items():
        for op in ops.values():
            for status in ("422", "401"):
                if status in op["responses"]:
                    ref = op["responses"][status]["content"]["application/json"]["schema"]["$ref"]
                    assert ref.endswith("/ErrorResponse"), (path, status)


def test_schema_marks_response_fields_present_and_request_fields_optional(client):
    """Generated TypeScript types depend on this: response arrays are never undefined, requests stay minimal."""
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert {"evidence", "flags", "geo", "evidenceTotal"} <= set(schemas["SiteResult"]["required"])
    assert "linkedRegistrations" in schemas["TrialRef"]["required"]
    assert sorted(schemas["RecommendRequest"]["required"]) == ["conditionText", "shortlistSize"]
    assert "ApiTimeWindow-Input" in schemas and "ApiTimeWindow-Output" in schemas

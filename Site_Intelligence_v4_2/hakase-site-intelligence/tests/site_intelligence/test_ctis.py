"""Step 5 — CTIS adapter, sponsor aliases, per-country status and cross-registry linkage (real records)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_ctgov import CTGOV_DIR, FakeTransport, _Response  # noqa: E402

from site_intelligence.acquisition import CtgovClient, CurlTransport, UrllibTransport
from site_intelligence.acquisition.ctis_client import CtisApiError, CtisClient, search_body
from site_intelligence.ingestion import LINK_CONFLICT, IngestionPipeline
from site_intelligence.ingestion.cli import main as ingest_cli
from site_intelligence.models import (
    CanonicalPhase,
    ClassSource,
    EndReason,
    EnrollmentType,
    Lifecycle,
    LocationClass,
    MaskingReason,
    MissingReason,
    RecruitingNow,
    Registry,
    SecondaryIdType,
    SponsorClass,
    TerminationCategory,
)
from site_intelligence.normalization.geography import country_to_iso
from site_intelligence.normalization.normalizer import normalize_record
from site_intelligence.normalization.sponsors import canonical_sponsor_key, sponsor_initials
from site_intelligence.normalization.terminology import MeshIndex, MeshMatcher, iter_descriptors
from site_intelligence.registries.ctgov import CtgovAdapter
from site_intelligence.registries.ctis import CtisAdapter, country_state, overall_state
from site_intelligence.storage import RawPayload, SqliteTrialRepository

FIXTURES = Path(__file__).parent / "fixtures"
CTIS_DIR = FIXTURES / "ctis"
NOVARTIS, GSK, VIR = "2023-510525-15-00", "2024-513860-25-00", "2024-516010-38-00"


class FakeCtisTransport:
    def __init__(self, pages: list[dict] | None = None) -> None:
        self.records = {p.stem: json.loads(p.read_text()) for p in CTIS_DIR.glob("*.json")}
        self.pages = pages or [{"data": [{"ctNumber": n} for n in self.records], "pagination": {"nextPage": False}}]
        self.posts: list[dict] = []

    def get_json(self, url, params=None):
        return self.records[url.rsplit("/", 1)[1]]

    def post_json(self, url, body):
        self.posts.append(body)
        return self.pages[len(self.posts) - 1]


@pytest.fixture(scope="module")
def matcher() -> MeshMatcher:
    return MeshMatcher(MeshIndex.build(iter_descriptors(FIXTURES / "desc_sample.xml"), mesh_version="2026"))


@pytest.fixture(scope="module")
def ctis() -> CtisAdapter:
    return CtisAdapter(CtisClient(FakeCtisTransport()))


@pytest.fixture(scope="module")
def results(ctis, matcher):
    out = {}
    for raw in ctis.from_files(CTIS_DIR):
        source = ctis.extract(ctis.decode(raw), raw)
        out[raw.registry_id] = normalize_record(source, ctis.vocabulary, adapter_version=ctis.adapter_version,
                                                matcher=matcher, capabilities=ctis.capabilities)
    return out


# ── status derivation ──────────────────────────────────────────────────────
def ev(*types):
    return [{"notificationType": t, "date": f"2025-01-{i + 1:02d}"} for i, t in enumerate(types)]


@pytest.mark.parametrize(("events", "code", "state"), [
    (ev("START_OF_TRIAL", "START_OF_RECRUITMENT"), 4, "RECRUITING"),
    (ev("START_OF_TRIAL", "START_OF_RECRUITMENT", "END_OF_RECRUITMENT"), 5, "RECRUITMENT_ENDED"),
    (ev("START_OF_TRIAL", "END_OF_TRIAL", "START_OF_RECRUITMENT", "END_OF_RECRUITMENT"), 8, "ENDED"),
    (ev("EARLY_TERMINATION"), 8, "EARLY_TERMINATION"),
    (ev("START_OF_TRIAL"), None, "STARTED"),
    (ev("START_OF_TRIAL", "START_OF_RECRUITMENT", "TEMPORARY_HALT"), None, "HALTED"),
    (ev("START_OF_TRIAL", "START_OF_RECRUITMENT", "TEMPORARY_HALT", "RESTART_TRIAL"), None, "RECRUITING"),
    ([], 4, "RECRUITING"),     # no events: verified code fallback
    ([], 8, "ENDED"),
    ([], 2, "AUTHORISED"),     # verified on a live record: "Authorised", no events
    ([], 99, "CODE_99"),       # unknown code: reported by the vocabulary, not guessed
    ([], None, "AUTHORISED"),
])
def test_country_state(events, code, state):
    assert country_state(events, code) == state


def test_overall_state():
    assert overall_state(["RECRUITMENT_ENDED", "ENDED", "EARLY_TERMINATION"], global_end=False) == "RECRUITMENT_ENDED"
    assert overall_state(["RECRUITMENT_ENDED", "RECRUITING"], global_end=False) == "RECRUITING"
    assert overall_state(["ENDED", "EARLY_TERMINATION"], global_end=False) == "ENDED"
    assert overall_state(["EARLY_TERMINATION"], global_end=True) == "EARLY_TERMINATION"
    assert overall_state([], global_end=False) is None


# ── real records ───────────────────────────────────────────────────────────
class TestRealCtisRecords:
    def test_novartis_matches_ctgov_status_and_country_terminations(self, results):
        t = results[NOVARTIS].trial
        assert (t.status.recruiting_now, t.status.lifecycle) == (RecruitingNow.NO, Lifecycle.ONGOING)
        assert t.phases == [CanonicalPhase.PHASE2]
        countries = {c.country_iso: c for c in t.country_statuses}
        assert len(countries) == 9
        nl = countries["NL"]
        assert nl.status.end_reason is EndReason.TERMINATED_EARLY
        assert (nl.termination.reason_raw, nl.termination.category) == (
            "Sponsor Decision", TerminationCategory.BUSINESS_OR_FUNDING)
        assert countries["CZ"].status.end_reason is EndReason.COMPLETED
        assert countries["FR"].planned_participants == 11 and countries["FR"].site_count == 8
        assert t.enrollment.count == 78 and t.enrollment.enrollment_type is EnrollmentType.PLANNED
        assert t.nct_id == "NCT06388941"
        assert t.therapeutic_area_branches == ["C20"]

    def test_gsk_integrated_phase_and_totals(self, results):
        t = results[GSK].trial
        assert t.phases == [CanonicalPhase.PHASE1, CanonicalPhase.PHASE2]  # code 9
        assert t.status.recruiting_now is RecruitingNow.YES
        assert t.enrollment.count == 675  # matches the public portal
        assert len(t.sponsors) == 1 and t.lead_sponsor.match_key == "glaxosmithkline"
        assert [(c.match_tier.value, c.mesh_ui) for c in t.conditions] == [("EXACT_TERM", "D010051")]

    def test_vir_sites_rest_of_world_and_transition(self, results):
        t = results[VIR].trial
        assert t.enrollment.count == 645 and t.is_transition_trial is True
        assert {(s.id_type, s.value) for s in t.secondary_ids} == {
            (SecondaryIdType.NCT, "NCT05356741"), (SecondaryIdType.EUDRACT, "2021-004731-91")}
        named = [loc for loc in t.locations if loc.location_class is LocationClass.NAMED]
        assert len(named) == 11
        porto = next(loc for loc in named if loc.city_normalized == "porto")
        assert (porto.department, porto.postcode, porto.country_iso) == (
            "Serviço de Oncologia Médica", "4200-072", "PT")
        row = [loc for loc in t.locations if loc.location_class is LocationClass.COUNTRY_ONLY]
        assert [(loc.country_iso, loc.masking_reason) for loc in row] == [
            ("AU", MaskingReason.NOT_PROVIDED_BY_REGISTRY)]

    def test_primary_completion_is_not_provided_not_missing(self, results):
        for result in results.values():
            missing = {m.field: m.reason for m in result.trial.missing_fields}
            assert missing["primary_completion_date"] is MissingReason.NOT_PROVIDED_BY_REGISTRY

    def test_sponsor_class_from_commercial_flag(self, results):
        lead = results[NOVARTIS].trial.lead_sponsor
        assert (lead.sponsor_class, lead.class_source, lead.match_key) == (
            SponsorClass.INDUSTRY, ClassSource.REGISTRY, "novartis")

    def test_no_personal_data_and_no_meddra(self, results):
        dumped = json.dumps([r.trial.model_dump(mode="json") for r in results.values()], ensure_ascii=False)
        for forbidden in ("julio.oliveira", "Pantoja", "@vir.bio", "+351", "termId", "meddra"):
            assert forbidden not in dumped

    def test_no_issues_on_real_records(self, results):
        assert all(not r.issues for r in results.values())


# ── helpers changed in Step 5 ──────────────────────────────────────────────
def test_country_iso_passthrough():
    assert (country_to_iso("AU"), country_to_iso("XX"), country_to_iso("au")) == ("AU", None, None)


@pytest.mark.parametrize(("name", "key"), [
    ("GSK", "glaxosmithkline"), ("Glaxosmithkline Research & Development Limited", "glaxosmithkline"),
    ("Supernus Pharmaceuticals, Inc.", "supernus"), ("Novartis Pharma AG", "novartis"),
    ("Merck KGaA", "merck kgaa"), ("Merck Sharp & Dohme LLC", "merck sharp dohme"),
    ("University of Oxford", "university of oxford"),
])
def test_canonical_sponsor_keys(name, key):
    assert canonical_sponsor_key(name) == key


def test_initials():
    assert [sponsor_initials(n) for n in ("GlaxoSmithKline", "Bristol-Myers Squibb", "AstraZeneca")] == [
        "gsk", "bms", "az"]


def test_mismatch_logged_once_per_label(matcher):
    record = json.loads((CTGOV_DIR / "NCT05655195.json").read_text())
    record["protocolSection"]["contactsLocationsModule"]["locations"] = [
        {"facility": "Lundbeck Investigational Site", "city": c, "country": "Denmark"} for c in ("Aarhus", "Odense",
                                                                                                "Aalborg")]
    adapter = CtgovAdapter()
    raw = RawPayload.from_json(record, registry=Registry.CTGOV, registry_id="NCT05655195", source_url="x",
                               channel="test", adapter_version="1.0.0")
    result = normalize_record(adapter.extract(record, raw), adapter.vocabulary, adapter_version="1.0.0",
                              matcher=matcher)
    mismatches = [i for i in result.issues if i.issue_type == "SPONSOR_LABEL_MISMATCH"]
    assert len(mismatches) == 1 and "(3 site(s))" in mismatches[0].detail
    assert all(loc.location_class is LocationClass.MASKED for loc in result.trial.locations)


def test_academic_sponsors_own_research_site_is_named(matcher):
    record = json.loads((CTGOV_DIR / "NCT05655195.json").read_text())  # MIT, class OTHER → academic
    record["protocolSection"]["contactsLocationsModule"]["locations"] = [
        {"facility": "Massachusetts Institute of Technology Research Site", "city": "Cambridge",
         "country": "United States"}]
    adapter = CtgovAdapter()
    raw = RawPayload.from_json(record, registry=Registry.CTGOV, registry_id="NCT05655195", source_url="x",
                               channel="test", adapter_version="1.0.0")
    trial = normalize_record(adapter.extract(record, raw), adapter.vocabulary, adapter_version="1.0.0",
                             matcher=matcher).trial
    assert trial.locations[0].location_class is LocationClass.NAMED


# ── client & transport ─────────────────────────────────────────────────────
class TestCtisClient:
    def test_retrieve_and_validation(self):
        client = CtisClient(FakeCtisTransport())
        assert client.retrieve(VIR)["ctNumber"] == VIR
        assert client.retrieve_url(VIR).endswith(f"/ctis-public-api/retrieve/{VIR}")

        class Odd:
            def get_json(self, url, params=None):
                return {"error": "nope"}

        with pytest.raises(CtisApiError):
            CtisClient(Odd()).retrieve(VIR)

    def test_search_body(self):
        body = search_body({"medicalCondition": "Alzheimer", "sponsor": None}, 2, 20)
        assert body == {"pagination": {"page": 2, "size": 20},
                        "sort": {"property": "decisionDate", "direction": "DESC"},
                        "searchCriteria": {"medicalCondition": "Alzheimer"}}

    @pytest.mark.parametrize("pagination", [
        lambda page: {"nextPage": page < 2},
        lambda page: {"totalPages": 2},
    ])
    def test_pagination_forms(self, pagination):
        pages = [{"data": [{"ctNumber": NOVARTIS}, {"ctNumber": GSK}], "pagination": pagination(1)},
                 {"data": [{"ctNumber": VIR}], "pagination": pagination(2)}]
        transport = FakeCtisTransport(pages=pages)
        numbers = list(CtisClient(transport).iter_ct_numbers(medical_condition="x", page_size=2))
        assert numbers == [NOVARTIS, GSK, VIR] and [b["pagination"]["page"] for b in transport.posts] == [1, 2]

    def test_unknown_response_shape_raises(self):
        with pytest.raises(CtisApiError, match="none of"):
            list(CtisClient(FakeCtisTransport(pages=[{"items": []}])).iter_ct_numbers(medical_condition="x"))

    def test_max_records(self):
        assert len(list(CtisClient(FakeCtisTransport()).iter_ct_numbers(max_records=2))) == 2


class TestPostTransport:
    def test_urllib_post(self):
        seen = {}

        def opener(request, timeout):
            seen.update(method=request.get_method(), data=request.data, ctype=request.get_header("Content-type"))
            return _Response(b'{"data": []}')

        assert UrllibTransport(opener=opener, min_interval=0).post_json("https://x", {"a": 1}) == {"data": []}
        assert seen == {"method": "POST", "data": b'{"a": 1}', "ctype": "application/json"}

    def test_curl_post(self):
        captured = {}

        def runner(cmd, **kw):
            captured["cmd"] = cmd
            return SimpleNamespace(returncode=0, stdout=b'{"ok": true}\n__HTTP_STATUS__:200', stderr=b"")

        assert CurlTransport(runner=runner, min_interval=0).post_json("https://x", {"a": 1}) == {"ok": True}
        assert "--data-binary" in captured["cmd"] and "POST" in captured["cmd"]


# ── ingestion + linkage ────────────────────────────────────────────────────
@pytest.fixture
def repo(tmp_path) -> SqliteTrialRepository:
    return SqliteTrialRepository(tmp_path / "si.sqlite3")


class TestLinkage:
    def test_both_registries_link_into_canonical_trials(self, repo, matcher):
        ctgov = CtgovAdapter(CtgovClient(FakeTransport()))
        IngestionPipeline(repo, ctgov, matcher=matcher).run(ctgov.from_files(CTGOV_DIR))
        ctis = CtisAdapter(CtisClient(FakeCtisTransport()))
        summary = IngestionPipeline(repo, ctis, matcher=matcher).run(ctis.from_files(CTIS_DIR))
        assert (summary.linkage.trials, summary.linkage.groups, summary.linkage.multi_registry_groups) == (8, 6, 2)
        assert repo.canonical_group(f"CTIS:{NOVARTIS}") == ["CTGOV:NCT06388941", f"CTIS:{NOVARTIS}"]
        assert repo.canonical_group(f"CTIS:{VIR}") == ["CTGOV:NCT05356741", f"CTIS:{VIR}"]
        assert repo.canonical_group(f"CTIS:{GSK}") == [f"CTIS:{GSK}"]
        assert repo.get_trial(f"CTIS:{NOVARTIS}").canonical_trial_id == "CTGOV:NCT06388941"

    def test_country_termination_is_stored(self, repo, matcher):
        ctis = CtisAdapter(CtisClient(FakeCtisTransport()))
        IngestionPipeline(repo, ctis, matcher=matcher).run(ctis.from_files(CTIS_DIR))
        row = sqlite3.connect(repo.path).execute(
            "SELECT termination_category, termination_reason_raw FROM country_status "
            "WHERE trial_uid = ? AND country_iso = 'NL'", (f"CTIS:{NOVARTIS}",)).fetchone()
        assert row == ("BUSINESS_OR_FUNDING", "Sponsor Decision")

    def test_same_registry_link_is_refused_and_logged_once(self, repo, matcher):
        """Two ClinicalTrials.gov trials sharing a EudraCT number (e.g. parent + extension) must stay apart."""
        records = []
        for nct in ("NCT00112073", "NCT01599442"):
            record = json.loads((CTGOV_DIR / f"{nct}.json").read_text())
            record["protocolSection"]["identificationModule"]["secondaryIdInfos"] = [
                {"id": "2010-012345-67", "type": "EUDRACT_NUMBER"}]
            records.append(record)
        ctgov = CtgovAdapter(CtgovClient(FakeTransport()))
        payloads = lambda: [ctgov._payload(r) for r in records]  # noqa: E731
        first = IngestionPipeline(repo, ctgov, matcher=matcher).run(payloads())
        assert first.linkage.groups == 2 and len(first.linkage.conflicts) == 1
        IngestionPipeline(repo, ctgov, matcher=matcher).run(payloads())
        assert repo.issue_counts()[LINK_CONFLICT] == 1  # not re-logged on the second run


# ── CLI ────────────────────────────────────────────────────────────────────
class TestCli:
    def test_ctis_files_show_and_link(self, tmp_path, capsys):
        db = str(tmp_path / "cli.sqlite3")
        assert ingest_cli(["--db", db, "files", "--dir", str(CTGOV_DIR), "--no-mesh"]) == 0
        assert ingest_cli(["--db", db, "--registry", "ctis", "files", "--dir", str(CTIS_DIR), "--no-mesh"]) == 0
        out = capsys.readouterr().out
        assert "8 registrations → 6 trials" in out
        assert ingest_cli(["--db", db, "show", NOVARTIS]) == 0
        captured = capsys.readouterr()
        assert json.loads(captured.out)["trial"]["registry"] == "CTIS"
        assert "CTGOV:NCT06388941" in captured.err
        assert ingest_cli(["--db", db, "link"]) == 0
        assert "2 registered in more than one registry" in capsys.readouterr().out

    def test_ctis_updates_require_condition(self, tmp_path, capsys):
        assert ingest_cli(["--db", str(tmp_path / "x.sqlite3"), "--registry", "ctis", "updates", "--no-mesh"]) == 2
        assert "--cond" in capsys.readouterr().err


def test_capped_ctis_update_via_search(repo, matcher):
    ctis = CtisAdapter(CtisClient(FakeCtisTransport()))
    summary = IngestionPipeline(repo, ctis, matcher=matcher).run(ctis.fetch_updates(None, condition="cancer"))
    assert summary.succeeded and summary.batch.new == 3


def test_reprocess_from_raw_store_without_network(tmp_path, capsys):
    db = str(tmp_path / "re.sqlite3")
    assert ingest_cli(["--db", db, "--registry", "ctis", "files", "--dir", str(CTIS_DIR), "--no-mesh"]) == 0
    capsys.readouterr()
    assert ingest_cli(["--db", db, "--registry", "ctis", "reprocess", "--no-mesh",
                       "--transport", "urllib"]) == 0
    out = capsys.readouterr().out
    assert "fetched 3 (raw new 0)" in out and "unchanged 3" in out

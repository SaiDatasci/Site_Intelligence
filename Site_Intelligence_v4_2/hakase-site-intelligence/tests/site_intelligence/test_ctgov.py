"""Step 4 — ClinicalTrials.gov adapter, normalisation and ingestion, on real API records."""
from __future__ import annotations

import io
import json
import urllib.error
from collections import Counter
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from site_intelligence.acquisition import (
    AutoTransport,
    CtgovClient,
    CurlTransport,
    RetryPolicy,
    TransportError,
    UrllibTransport,
)
from site_intelligence.acquisition.ctgov_client import last_update_filter
from site_intelligence.ingestion import EXTRACT_FAILED, IngestionPipeline
from site_intelligence.ingestion.cli import main as ingest_cli
from site_intelligence.models import (
    CanonicalPhase,
    ClassSource,
    DatePrecision,
    EndReason,
    EnrollmentType,
    GeoPrecision,
    Lifecycle,
    LocationClass,
    MaskingReason,
    MeshMatchTier,
    RecruitingNow,
    Registry,
    SecondaryIdType,
    SponsorClass,
    TerminationCategory,
)
from site_intelligence.normalization.dates import parse_partial_date
from site_intelligence.normalization.geography import country_to_iso, normalize_city
from site_intelligence.normalization.normalizer import normalize_record
from site_intelligence.normalization.placeholders import detect_placeholder
from site_intelligence.normalization.sponsors import infer_sponsor_class, sponsor_match_key
from site_intelligence.normalization.termination import classify_termination
from site_intelligence.normalization.terminology import MeshIndex, MeshMatcher, iter_descriptors
from site_intelligence.registries.ctgov import CtgovAdapter
from site_intelligence.storage import RawPayload, RunStatus, SqliteTrialRepository

FIXTURES = Path(__file__).parent / "fixtures"
CTGOV_DIR = FIXTURES / "ctgov"


# ── shared fixtures ────────────────────────────────────────────────────────
class FakeTransport:
    """Serves saved records; records every call."""

    def __init__(self, pages: list[dict] | None = None, fail_after: int | None = None) -> None:
        self.records = {p.stem: json.loads(p.read_text()) for p in CTGOV_DIR.glob("*.json")}
        self.pages = pages or []
        self.calls: list[tuple[str, dict]] = []
        self.fail_after = fail_after

    def get_json(self, url, params=None):
        self.calls.append((url, dict(params or {})))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise TransportError("HTTP 503 for test", status=503, url=url)
        if "/studies/" in url:
            return self.records[url.rsplit("/", 1)[1]]
        return self.pages[len(self.calls) - 1] if self.pages else {"studies": list(self.records.values())}


@pytest.fixture(scope="module")
def matcher() -> MeshMatcher:
    return MeshMatcher(MeshIndex.build(iter_descriptors(FIXTURES / "desc_sample.xml"), mesh_version="2026"))


@pytest.fixture(scope="module")
def adapter() -> CtgovAdapter:
    return CtgovAdapter(CtgovClient(FakeTransport()))


@pytest.fixture(scope="module")
def trials(adapter, matcher):
    out = {}
    for raw in adapter.from_files(CTGOV_DIR):
        source = adapter.extract(adapter.decode(raw), raw)
        out[raw.registry_id] = normalize_record(source, adapter.vocabulary,
                                                adapter_version=adapter.adapter_version, matcher=matcher)
    return out


# ── helpers ────────────────────────────────────────────────────────────────
class TestHelpers:
    @pytest.mark.parametrize(("raw", "precision", "iso"), [
        ("2022-04-13", DatePrecision.DAY, "2022-04-13"),
        ("2005-04", DatePrecision.MONTH, "2005-04"),
        ("2010", DatePrecision.YEAR, "2010"),
        ("25 Apr 2022", DatePrecision.DAY, "2022-04-25"),
        ("25/04/2022", DatePrecision.DAY, "2022-04-25"),
        ("2024-03-01T10:00:00Z", DatePrecision.DAY, "2024-03-01"),
    ])
    def test_dates(self, raw, precision, iso):
        parsed = parse_partial_date(raw)
        assert (parsed.precision, parsed.iso()) == (precision, iso)

    @pytest.mark.parametrize("raw", [None, "", "soon", "2021-13-01"])
    def test_bad_dates(self, raw):
        assert parse_partial_date(raw) is None

    @pytest.mark.parametrize(("raw", "iso"), [
        ("United States", "US"), ("Turkey (Türkiye)", "TR"), ("Korea, Republic of", "KR"),
        ("Czechia", "CZ"), ("czech republic", "CZ"), ("Iran, Islamic Republic of", "IR"),
        ("Russian Federation", "RU"), ("Taiwan", "TW"), ("Côte D'Ivoire", "CI"), ("Atlantis", None), (None, None),
    ])
    def test_countries(self, raw, iso):
        assert country_to_iso(raw) == iso

    def test_cities(self):
        assert normalize_city("Saint-Herblain Cedex") == "saint-herblain"
        assert normalize_city("  Paris  CEDEX 12 ") == "paris"
        assert normalize_city("  ") is None

    def test_sponsor_keys_and_classes(self):
        assert sponsor_match_key("Novartis Pharmaceuticals") == "novartis"
        assert sponsor_match_key("Vir Biotechnology, Inc.") == "vir biotechnology"
        assert sponsor_match_key("GWT-TUD GmbH") == "gwt tud"
        assert infer_sponsor_class("Massachusetts Institute of Technology", SponsorClass.OTHER) == (
            SponsorClass.ACADEMIC_OR_HOSPITAL, ClassSource.INFERRED)
        assert infer_sponsor_class("GWT-TUD GmbH", SponsorClass.OTHER) == (SponsorClass.OTHER, ClassSource.REGISTRY)
        assert infer_sponsor_class("Pfizer", SponsorClass.INDUSTRY) == (SponsorClass.INDUSTRY, ClassSource.REGISTRY)

    @pytest.mark.parametrize(("text", "category"), [
        ("recrution number was not reached", TerminationCategory.RECRUITMENT),  # real, misspelled
        ("Slow enrollment", TerminationCategory.RECRUITMENT),
        ("Sponsor decision", TerminationCategory.BUSINESS_OR_FUNDING),
        ("Safety concerns and slow enrollment", TerminationCategory.SAFETY),
        ("Futility at interim analysis", TerminationCategory.EFFICACY),
        ("PI left the institution", TerminationCategory.OTHER),
        (None, TerminationCategory.NOT_STATED),
    ])
    def test_termination(self, text, category):
        assert classify_termination(text) == category


JANSSEN = "JANSSEN Alzheimer Immunotherapy Research & Development, LLC"


@pytest.mark.parametrize(("facility", "lead", "others", "expected"), [
    # real names from NCT00112073 — must stay NAMED despite "Alzheimer"/"Research" in the sponsor name
    ("UCSD Shiley-Marcos Alzheimer's Disease Research Center", JANSSEN, ["Pfizer"], None),
    ("Mayo Clinic Department of Neurology - Alzheimer's Disease Research Center", JANSSEN, ["Pfizer"], None),
    ("Pharmacology Research Institute", JANSSEN, ["Pfizer"], None),
    ("Mayo Clinic Research Site", "Novartis Pharmaceuticals", [], None),
    ("Krankenhaus Dresden-Friedrichstadt", "GWT-TUD GmbH", [], None),
    ("Novartis Investigative Site", "Novartis Pharmaceuticals", [], (MaskingReason.SPONSOR_PLACEHOLDER, False)),
    ("Novartis Research Site", "Novartis Pharmaceuticals", [], (MaskingReason.SPONSOR_PLACEHOLDER, False)),
    ("Pfizer Investigational Site", JANSSEN, ["Pfizer"], (MaskingReason.SPONSOR_PLACEHOLDER, True)),
    ("GSK Investigational Site", "GlaxoSmithKline", [], (MaskingReason.SPONSOR_PLACEHOLDER, False)),  # alias
    ("Sage Investigational Site", "Supernus Pharmaceuticals, Inc.", [], (MaskingReason.SPONSOR_PLACEHOLDER, False)),
    ("ACW Investigative Site 101", "Actinogen Medical", [], (MaskingReason.SPONSOR_PLACEHOLDER, False)),
    ("BMS Investigational Site", "Bristol-Myers Squibb", [], (MaskingReason.SPONSOR_PLACEHOLDER, False)),  # initials
    ("Lundbeck Investigational Site", "Novartis Pharmaceuticals", [], (MaskingReason.SPONSOR_PLACEHOLDER, True)),
    ("Investigational site number #100", "Vir Biotechnology, Inc.", [], (MaskingReason.GENERIC_PLACEHOLDER, False)),
    ("Research Site", "AstraZeneca", [], (MaskingReason.GENERIC_PLACEHOLDER, False)),
    ("Site 104", "X", [], (MaskingReason.GENERIC_PLACEHOLDER, False)),
    ("", "X", [], (MaskingReason.EMPTY_NAME, False)),
])
def test_placeholders(facility, lead, others, expected):
    verdict = detect_placeholder(facility, lead_sponsor=lead, other_sponsors=others)
    assert (None if verdict is None else (verdict.reason, verdict.label_mismatch)) == expected


# ── normalisation of the real records ──────────────────────────────────────
class TestRealRecords:
    def test_all_five_normalise(self, trials):
        assert set(trials) == {"NCT00112073", "NCT01599442", "NCT05356741", "NCT05655195", "NCT06388941"}

    def test_completed_industry_trial(self, trials):
        t = trials["NCT00112073"].trial
        assert (t.status.recruiting_now, t.status.lifecycle, t.status.end_reason) == (
            RecruitingNow.NO, Lifecycle.ENDED, EndReason.COMPLETED)
        assert t.start_date.iso() == "2005-04" and t.start_date.precision is DatePrecision.MONTH
        assert (t.enrollment.count, t.enrollment.enrollment_type) == (234, EnrollmentType.ACTUAL)
        assert [s.match_key for s in t.sponsors] == ["janssen", "pfizer"]  # canonical (alias table)
        assert all(loc.location_class is LocationClass.NAMED for loc in t.locations)  # no false masking
        assert t.conditions[0].match_tier is MeshMatchTier.CTGOV_DERIVED and t.conditions[0].mesh_ui == "D000544"

    def test_terminated_observational_trial(self, trials):
        t = trials["NCT01599442"].trial
        assert t.status.end_reason is EndReason.TERMINATED_EARLY
        assert t.termination.category is TerminationCategory.RECRUITMENT
        assert t.phases == [CanonicalPhase.NOT_APPLICABLE]  # observational → no phase
        assert {c.mesh_ui for c in t.conditions} == {"D003924", "D017719", "D000089802"}
        assert all(c.match_tier is MeshMatchTier.CTGOV_DERIVED for c in t.conditions)  # no unmapped noise

    def test_numbered_placeholders_and_location_status(self, trials):
        t = trials["NCT05356741"].trial
        assert t.phases == [CanonicalPhase.PHASE1, CanonicalPhase.PHASE2]
        assert t.enrollment.enrollment_type is EnrollmentType.PLANNED  # ESTIMATED
        classes = Counter((loc.location_class, loc.masking_reason) for loc in t.locations)
        assert classes == {(LocationClass.MASKED, MaskingReason.GENERIC_PLACEHOLDER): 11,
                           (LocationClass.NAMED, MaskingReason.NONE): 1}
        assert {loc.status.recruiting_now for loc in t.locations} == {RecruitingNow.YES, RecruitingNow.NO}
        # no registry MeSH on this record → our text matcher fills the gap
        assert [(c.match_tier, c.mesh_ui) for c in t.conditions] == [(MeshMatchTier.TOKEN_MATCH, "D009369")]
        assert {(s.id_type, s.value) for s in t.secondary_ids} >= {(SecondaryIdType.SPONSOR_PROTOCOL, "VIR-5818-V101")}

    def test_academic_sponsor_inferred(self, trials):
        t = trials["NCT05655195"].trial
        assert t.phases == [CanonicalPhase.NOT_APPLICABLE]  # ["NA"]
        assert (t.lead_sponsor.sponsor_class, t.lead_sponsor.class_source) == (
            SponsorClass.ACADEMIC_OR_HOSPITAL, ClassSource.INFERRED)
        assert [c.mesh_ui for c in t.conditions] == ["D000544"]  # 6 Alzheimer texts collapse into one

    def test_sponsor_masked_trial_with_ctis_link(self, trials):
        result = trials["NCT06388941"]
        t = result.trial
        classes = Counter(loc.location_class for loc in t.locations)
        assert classes == {LocationClass.MASKED: 38, LocationClass.NAMED: 2}
        assert {loc.masking_reason for loc in t.locations if loc.location_class is LocationClass.MASKED} == {
            MaskingReason.SPONSOR_PLACEHOLDER}
        assert t.eu_ct_number == "2023-510525-15-00"
        assert "TR" in {loc.country_iso for loc in t.locations}  # "Turkey (Türkiye)"
        assert not [i for i in result.issues if i.issue_type == "UNMAPPED_COUNTRY"]

    def test_coordinates_are_city_precision(self, trials):
        geos = [loc.geo for r in trials.values() for loc in r.trial.locations if loc.geo]
        assert geos and {g.precision for g in geos} == {GeoPrecision.CITY}

    def test_contacts_are_not_extracted(self, trials):
        dumped = json.dumps([r.trial.model_dump(mode="json") for r in trials.values()])
        assert "mit.edu" not in dumped and "617-258" not in dumped

    def test_without_mesh_index(self, adapter):
        raw = next(r for r in adapter.from_files(CTGOV_DIR) if r.registry_id == "NCT05356741")
        result = normalize_record(adapter.extract(adapter.decode(raw), raw), adapter.vocabulary,
                                  adapter_version="1.0.0", matcher=None)
        assert [c.match_tier for c in result.trial.conditions] == [MeshMatchTier.UNMAPPED]


# ── acquisition ────────────────────────────────────────────────────────────
class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code, retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://x", code, "err", headers, None)


class TestTransport:
    def test_retries_then_succeeds_and_honours_retry_after(self):
        outcomes = [_http_error(503, "2"), _http_error(429), _Response(b'{"ok": 1}')]
        sleeps: list[float] = []

        def opener(request, timeout):
            item = outcomes.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        transport = UrllibTransport(opener=opener, sleep=sleeps.append, min_interval=0,
                                    retry=RetryPolicy(attempts=4, base_delay=1))
        assert transport.get_json("https://x", {"a": 1, "b": None}) == {"ok": 1}
        assert sleeps == [2.0, 2.0]  # Retry-After honoured, then exponential backoff (1 * 2**1)

    def test_client_errors_are_not_retried(self):
        calls = []

        def opener(request, timeout):
            calls.append(1)
            raise _http_error(404)

        with pytest.raises(TransportError) as info:
            UrllibTransport(opener=opener, sleep=lambda s: None, min_interval=0).get_json("https://x")
        assert info.value.status == 404 and len(calls) == 1

    def test_curl_status_parsing(self):
        def runner(cmd, **kw):
            return SimpleNamespace(returncode=0, stdout=b'{"studies": []}\n__HTTP_STATUS__:200', stderr=b"")

        assert CurlTransport(runner=runner, min_interval=0).get_json("https://x") == {"studies": []}

        def forbidden(cmd, **kw):
            return SimpleNamespace(returncode=0, stdout=b"denied\n__HTTP_STATUS__:403", stderr=b"")

        with pytest.raises(TransportError) as info:
            CurlTransport(runner=forbidden, min_interval=0).get_json("https://x")
        assert info.value.status == 403

    def test_auto_switches_to_curl_after_403(self):
        class Blocked:
            calls = 0

            def get_json(self, url, params=None):
                Blocked.calls += 1
                raise TransportError("HTTP 403", status=403)

        class Works:
            def get_json(self, url, params=None):
                return {"via": "curl"}

        auto = AutoTransport(primary=Blocked(), fallback=Works())
        assert auto.get_json("https://x") == {"via": "curl"}
        assert auto.get_json("https://x") == {"via": "curl"}
        assert Blocked.calls == 1 and auto.using_fallback


class TestClient:
    def test_pagination_and_params(self):
        records = [json.loads(p.read_text()) for p in sorted(CTGOV_DIR.glob("*.json"))]
        pages = [{"studies": records[:2], "nextPageToken": "t2"}, {"studies": records[2:4], "nextPageToken": "t3"},
                 {"studies": records[4:]}]
        transport = FakeTransport(pages=pages)
        got = list(CtgovClient(transport).iter_studies(since=date(2026, 1, 1), condition="Alzheimer", page_size=2))
        assert len(got) == 5 and len(transport.calls) == 3
        first, second = transport.calls[0][1], transport.calls[1][1]
        assert first["filter.advanced"] == "AREA[LastUpdatePostDate]RANGE[2026-01-01,MAX]"
        assert first["query.cond"] == "Alzheimer" and "pageToken" not in first and second["pageToken"] == "t2"

    def test_max_records_stops_early(self):
        transport = FakeTransport()
        assert len(list(CtgovClient(transport).iter_studies(max_records=2))) == 2

    def test_filter_format(self):
        assert last_update_filter(date(2026, 10, 1)) == "AREA[LastUpdatePostDate]RANGE[2026-10-01,MAX]"


# ── ingestion pipeline ─────────────────────────────────────────────────────
@pytest.fixture
def repo(tmp_path) -> SqliteTrialRepository:
    return SqliteTrialRepository(tmp_path / "si.sqlite3")


class TestPipeline:
    def test_ingest_idempotent_and_no_repeat_issues(self, repo, adapter, matcher):
        pipeline = IngestionPipeline(repo, adapter, matcher=matcher, batch_size=2)
        first = pipeline.run(adapter.from_files(CTGOV_DIR))
        assert first.succeeded and (first.batch.new, first.raw_new) == (5, 5)
        issues_after_first = sum(repo.issue_counts().values())
        second = pipeline.run(adapter.from_files(CTGOV_DIR))
        assert (second.batch.unchanged, second.raw_new) == (5, 0)
        assert sum(repo.issue_counts().values()) == issues_after_first
        stats = repo.stats()
        assert stats["locations_by_class"] == {"NAMED": 31, "MASKED": 49}
        assert repo.trial_uids_for_identifier(SecondaryIdType.EU_CT, "2023-510525-15-00") == ["CTGOV:NCT06388941"]

    def test_imports_never_move_the_watermark(self, repo, adapter, matcher):
        IngestionPipeline(repo, adapter, matcher=matcher).run(adapter.from_files(CTGOV_DIR), scope="")
        assert repo.last_watermark(Registry.CTGOV) is None

    def test_update_run_advances_watermark_to_newest_record(self, repo, adapter, matcher):
        payloads = adapter.fetch_updates(date(2000, 1, 1))
        summary = IngestionPipeline(repo, adapter, matcher=matcher).run(payloads, advance_watermark=True)
        assert summary.run.watermark_after == "2026-10-15"  # NCT06388941 lastUpdatePostDate
        assert repo.last_watermark(Registry.CTGOV) == "2026-10-15"

    def test_bad_record_is_isolated(self, repo, adapter, matcher):
        good = list(adapter.from_files(CTGOV_DIR))[:2]
        broken = RawPayload.from_json({"protocolSection": {"identificationModule": {"nctId": "NCT123"}}},
                                      registry=Registry.CTGOV, registry_id="NCT123", source_url="x",
                                      channel="test", adapter_version="1.0.0")
        summary = IngestionPipeline(repo, adapter, matcher=matcher).run([good[0], broken, good[1]])
        assert summary.succeeded and summary.batch.new == 2
        assert summary.issues[EXTRACT_FAILED] == 1

    def test_fetch_failure_keeps_data_and_does_not_advance(self, repo, matcher):
        failing = CtgovAdapter(CtgovClient(FakeTransport(fail_after=2)))
        payloads = (failing.fetch_one(n) for n in ["NCT00112073", "NCT01599442", "NCT05356741"])
        summary = IngestionPipeline(repo, failing, matcher=matcher).run(payloads, advance_watermark=True)
        assert summary.run.status == RunStatus.FAILED.value and "503" in summary.error
        assert summary.batch.new == 2  # the two fetched before the failure were saved
        assert repo.last_watermark(Registry.CTGOV) is None


# ── CLI ────────────────────────────────────────────────────────────────────
class TestCli:
    def test_files_show_issues(self, tmp_path, capsys):
        db = str(tmp_path / "cli.sqlite3")
        assert ingest_cli(["--db", db, "files", "--dir", str(CTGOV_DIR), "--no-mesh"]) == 0
        assert "new 5" in capsys.readouterr().out
        assert ingest_cli(["--db", db, "show", "NCT06388941"]) == 0
        shown = json.loads(capsys.readouterr().out)
        assert shown["trial"]["linkedRegistrations"][0]["idType"] == "EU_CT"
        assert shown["locationSummary"] == {"named": 2, "masked": 38, "countryOnly": 0, "unplaceable": 0}
        assert ingest_cli(["--db", db, "issues"]) == 0
        assert ingest_cli(["--db", db, "show", "NCT99999999"]) == 1

    def test_first_update_needs_since(self, tmp_path, capsys):
        db = str(tmp_path / "cli.sqlite3")
        assert ingest_cli(["--db", db, "updates", "--cond", "Alzheimer", "--no-mesh"]) == 2
        assert "--since" in capsys.readouterr().err

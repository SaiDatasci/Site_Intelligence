"""MeSH supplementary concept records (rare diseases), the fingerprint fix and transport reporting."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from test_ctgov import CTGOV_DIR, FakeTransport  # noqa: E402

from site_intelligence.acquisition import CtgovClient
from site_intelligence.ingestion import IngestionPipeline
from site_intelligence.models import MeshMatchTier, Registry
from site_intelligence.normalization.normalizer import normalize_record
from site_intelligence.normalization.terminology import (
    MeshIndex,
    MeshLoadError,
    MeshMatcher,
    detect_mesh_version,
    iter_descriptors,
)
from site_intelligence.normalization.terminology.cli import main as mesh_cli
from site_intelligence.normalization.terminology.mesh_loader import iter_supplementals
from site_intelligence.registries.ctgov import CtgovAdapter
from site_intelligence.storage import RawPayload, SqliteTrialRepository

FIXTURES = Path(__file__).parent / "fixtures"
DESC, SUPP = FIXTURES / "desc_sample.xml", FIXTURES / "supp_sample.xml"


@pytest.fixture(scope="module")
def index() -> MeshIndex:
    return MeshIndex.build(iter_descriptors(DESC), mesh_version="2026", supplementals=iter_supplementals(SUPP))


@pytest.fixture(scope="module")
def matcher(index) -> MeshMatcher:
    return MeshMatcher(index)


class TestLoader:
    def test_default_keeps_rare_diseases_only(self):
        scrs = {s.ui: s for s in iter_supplementals(SUPP)}
        assert set(scrs) == {"C536594", "C567463", "C000723354", "C565000"}  # chemical class excluded
        assert scrs["C536594"].mapped_to == ("D010051",)  # "*" main-heading marker stripped
        assert scrs["C536594"].entry_terms == ("HOTS syndrome",)

    def test_all_classes(self):
        assert len(list(iter_supplementals(SUPP, classes=None))) == 5

    def test_wrong_file(self):
        with pytest.raises(MeshLoadError, match="SupplementalRecordSet"):
            list(iter_supplementals(DESC))

    def test_version_from_supp_name(self):
        assert detect_mesh_version(Path("supp2026.gz")) == "2026"


class TestIndex:
    def test_inherited_trees_and_meta(self, index):
        info = index.info("C536594")
        assert info.supplemental and info.mapped_to == ("D010051",)
        assert info.tree_numbers == index.info("D010051").tree_numbers
        assert index.info("C000723354").tree_numbers == ()  # mapped to an unknown descriptor
        assert index.meta["descriptor_count"] == 13
        assert (index.meta["supplementary_count"], index.meta["supplementary_without_tree"]) == (4, 1)

    def test_round_trip(self, index, tmp_path):
        loaded = MeshIndex.load(index.save(tmp_path / "idx.json.gz"))
        assert loaded.info("C536594") == index.info("C536594")
        assert loaded.info("D010051").supplemental is False


class TestMatching:
    def test_ctgov_scr_code_resolves_with_trees(self, matcher):
        result = matcher.from_ctgov_ui("C567463")
        assert result.tier is MeshMatchTier.CTGOV_DERIVED
        assert any(t.startswith("C10") for t in result.tree_numbers)

    def test_rare_disease_text_matches(self, matcher):
        result = matcher.match("Hereditary Ovarian Tumour Syndrome")
        assert (result.tier, result.mesh_ui) == (MeshMatchTier.ENTRY_TERM, "C536594")
        assert matcher.index.in_any_prefix(result.mesh_ui, ["C04"])  # counts as oncology via its heading

    def test_descriptor_wins_ties(self, matcher):
        result = matcher.match("cold")
        assert result.mesh_ui == "D003139"  # descriptor before the supplementary concept sharing the term
        assert "C565000" in result.candidates


class TestNormalisation:
    def test_ctgov_scr_condition_has_no_issue(self, matcher):
        record = json.loads((CTGOV_DIR / "NCT00112073.json").read_text())
        record = copy.deepcopy(record)
        record["derivedSection"]["conditionBrowseModule"]["meshes"] = [
            {"id": "C567463", "term": "Alzheimer Disease, Familial, Type 9"}]
        adapter = CtgovAdapter(CtgovClient(FakeTransport()))
        raw = RawPayload.from_json(record, registry=Registry.CTGOV, registry_id="NCT00112073",
                                   source_url="x", channel="test", adapter_version="1.0.0")
        result = normalize_record(adapter.extract(record, raw), adapter.vocabulary,
                                  adapter_version="1.0.0", matcher=matcher)
        cond = result.trial.conditions[0]
        assert (cond.match_tier, cond.mesh_ui) == (MeshMatchTier.CTGOV_DERIVED, "C567463")
        assert cond.mesh_tree_numbers and not [i for i in result.issues if i.issue_type == "MESH_UI_NOT_IN_INDEX"]


def test_same_trial_via_file_then_api_is_unchanged(tmp_path, matcher):
    repo = SqliteTrialRepository(tmp_path / "si.sqlite3")
    adapter = CtgovAdapter(CtgovClient(FakeTransport()))
    pipeline = IngestionPipeline(repo, adapter, matcher=matcher)
    pipeline.run(adapter.from_files(CTGOV_DIR))                       # channel ctgov_file_import
    summary = pipeline.run(adapter.fetch_one(n) for n in ["NCT05356741", "NCT06388941"])  # channel api
    assert (summary.batch.unchanged, summary.batch.updated) == (2, 0)
    assert repo.get_trial("CTGOV:NCT05356741").provenance.channel == "ctgov_api_v2"


class TestBuildCli:
    def test_build_with_supp(self, tmp_path, capsys):
        out = tmp_path / "mesh_index_2026.json.gz"
        assert mesh_cli(["build", "--xml", str(DESC), "--supp", str(SUPP), "--mesh-version", "2026",
                         "--out", str(out)]) == 0
        assert "supplementary concepts : 4" in capsys.readouterr().out
        assert MeshIndex.load(out).info("C536594").supplemental

    def test_supp_classes_option(self, tmp_path, capsys):
        out = tmp_path / "i.json.gz"
        assert mesh_cli(["build", "--xml", str(DESC), "--supp", str(SUPP), "--mesh-version", "2026",
                         "--supp-classes", "disease,chemical", "--out", str(out)]) == 0
        assert MeshIndex.load(out).meta["supplementary_count"] == 5
        assert mesh_cli(["build", "--xml", str(DESC), "--supp", str(SUPP), "--mesh-version", "2026",
                         "--supp-classes", "drugs", "--out", str(out)]) == 2

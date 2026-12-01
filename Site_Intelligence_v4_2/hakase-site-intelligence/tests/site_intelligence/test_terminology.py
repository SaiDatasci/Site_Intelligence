from __future__ import annotations

import csv
import gzip
import json
import shutil
from pathlib import Path

import pytest

from site_intelligence.models import ConditionRef, MeshMatchTier
from site_intelligence.normalization.terminology import (
    MeshIndex,
    MeshIndexError,
    MeshLoadError,
    MeshMatcher,
    detect_mesh_version,
    is_non_disease,
    iter_descriptors,
    normalize,
    parse_branches,
)
from site_intelligence.normalization.terminology import mesh_index as mesh_index_module
from site_intelligence.normalization.terminology.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "desc_sample.xml"


@pytest.fixture(scope="module")
def index() -> MeshIndex:
    return MeshIndex.build(iter_descriptors(FIXTURE), mesh_version="2026")


@pytest.fixture(scope="module")
def matcher(index) -> MeshMatcher:
    return MeshMatcher(index)


# ── Text normaliser ────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ovarian Neoplasms", "ovarian neoplasm"),
        ("ALZHEIMER'S DISEASE", "alzheimer disease"),
        ("Alzheimer’s disease", "alzheimer disease"),
        ("Type II Diabetes", "type 2 diabete"),
        ("Leukaemia; tumours", "leukemia tumor"),
        ("Oesophageal Haemorrhage", "esophageal hemorrhage"),
        ("Non-Small-Cell Lung", "non small cell lung"),
        ("Méniere disease", "meniere disease"),
        ("AIDS", "aids"),
        ("Lupus", "lupus"),
    ],
)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


# ── Loader ─────────────────────────────────────────────────────────────────
class TestLoader:
    def test_reads_only_own_terms(self):
        descriptors = {d.ui: d for d in iter_descriptors(FIXTURE)}
        assert len(descriptors) == 13
        neoplasms = descriptors["D009369"]
        assert neoplasms.name == "Neoplasms"
        assert neoplasms.tree_numbers == ("C04",)
        assert set(neoplasms.entry_terms) == {"Neoplasm", "Tumors", "Tumor", "Cancer", "Cancers", "Malignancy"}
        # strings from qualifier / pharmacological-action / see-related blocks are ignored
        all_terms = {t for d in descriptors.values() for t in (d.name, *d.entry_terms)}
        assert "diagnosis" not in all_terms
        assert "Antineoplastic Agents" not in all_terms
        assert "Dementia" not in all_terms

    def test_gzip_input(self, tmp_path):
        gz = tmp_path / "desc2026.xml.gz"
        with FIXTURE.open("rb") as src, gzip.open(gz, "wb") as dst:
            shutil.copyfileobj(src, dst)
        assert sum(1 for _ in iter_descriptors(gz)) == 13
        assert detect_mesh_version(gz) == "2026"

    def test_wrong_file_and_errors(self, tmp_path):
        qual = tmp_path / "qual2026.xml"
        qual.write_text('<?xml version="1.0"?><QualifierRecordSet><QualifierRecord/></QualifierRecordSet>')
        with pytest.raises(MeshLoadError, match="DescriptorRecordSet"):
            list(iter_descriptors(qual))
        broken = tmp_path / "desc2026.xml"
        broken.write_text("<DescriptorRecordSet><DescriptorRecord>")
        with pytest.raises(MeshLoadError, match="malformed"):
            list(iter_descriptors(broken))
        with pytest.raises(MeshLoadError, match="not found"):
            list(iter_descriptors(tmp_path / "missing.xml"))


# ── Index ──────────────────────────────────────────────────────────────────
class TestIndex:
    def test_keys_include_inverted_names(self, index):
        assert index.name_keys["non small cell lung carcinoma"] == ("D002289",)
        assert index.name_keys["type 2 diabete mellitus"] == ("D003924",)
        assert set(index.entry_keys["cold"]) == {"D003080", "D003139"}

    def test_round_trip(self, index, tmp_path):
        path = index.save(tmp_path / "mesh_index_2026.json.gz")
        loaded = MeshIndex.load(path)
        assert loaded.descriptors == index.descriptors
        assert loaded.name_keys == index.name_keys
        assert loaded.meta["attribution"].startswith("Medical Subject Headings")

    def test_rejects_stale_normaliser(self, index, tmp_path, monkeypatch):
        path = index.save(tmp_path / "idx.json.gz")
        monkeypatch.setattr(mesh_index_module, "NORMALIZER_VERSION", "999")
        with pytest.raises(MeshIndexError, match="rebuild"):
            MeshIndex.load(path)

    def test_missing_index(self, tmp_path):
        with pytest.raises(MeshIndexError, match="build"):
            MeshIndex.load(tmp_path / "nope.json.gz")

    def test_prefix_checks(self, index):
        assert index.in_any_prefix("D010051", ["C04"])
        assert index.in_any_prefix("D000544", ["F03"])
        assert not index.in_any_prefix("D068877", ["C"])
        assert not index.in_any_prefix("D999999", ["C"])


# ── Matcher tiers ──────────────────────────────────────────────────────────
class TestMatcher:
    @pytest.mark.parametrize(
        ("text", "tier", "ui"),
        [
            ("Ovarian Neoplasms", MeshMatchTier.EXACT_TERM, "D010051"),
            ("Non-small cell lung carcinoma", MeshMatchTier.EXACT_TERM, "D002289"),
            ("Type II Diabetes Mellitus", MeshMatchTier.EXACT_TERM, "D003924"),
            ("Ovarian cancer", MeshMatchTier.ENTRY_TERM, "D010051"),
            ("NSCLC", MeshMatchTier.ENTRY_TERM, "D002289"),
            ("Gleevec", MeshMatchTier.ENTRY_TERM, "D068877"),  # whole-text synonyms allowed in any category
            ("Participants with Locally Advanced or Metastatic HER2-Expressing Cancers",
             MeshMatchTier.TOKEN_MATCH, "D009369"),
            ("patients with all stages of ovarian cancer", MeshMatchTier.TOKEN_MATCH, "D010051"),
            ("relapsed ALL in children", MeshMatchTier.TOKEN_MATCH, "D054198"),
            ("hearing aids users with cancer", MeshMatchTier.TOKEN_MATCH, "D009369"),
            ("AIDS-related complications", MeshMatchTier.TOKEN_MATCH, "D000163"),
        ],
    )
    def test_tiers(self, matcher, text, tier, ui):
        result = matcher.match(text)
        assert (result.tier, result.mesh_ui) == (tier, ui)

    @pytest.mark.parametrize(
        "text",
        [
            "NA - healthy volunteers",
            "Not applicable (submitted trial is a bioequivalence study in healthy subject).",
            "Healthy participants (part 1 and part 2)",
            "Not applicable (submitted trial is a study in healthy subjects).",
        ],
    )
    def test_non_disease_real_ctis_strings(self, matcher, text):
        assert is_non_disease(text)
        assert matcher.match(text).tier is MeshMatchTier.NON_DISEASE

    def test_generic_words_never_match_alone(self, matcher):
        assert matcher.match("Chronic disease").tier is MeshMatchTier.UNMAPPED
        assert matcher.match("disease").tier is MeshMatchTier.EXACT_TERM  # whole-text exact is still allowed
        assert matcher.match("a study of all participants").tier is MeshMatchTier.UNMAPPED

    def test_token_match_ignores_non_disease_categories(self, matcher):
        assert matcher.match("patients receiving Gleevec daily").tier is MeshMatchTier.UNMAPPED

    def test_ambiguity_ranked_and_kept(self, matcher):
        result = matcher.match("cold")
        assert result.mesh_ui == "D003139"  # disease category ranked first
        assert result.candidates == ("D003139", "D003080")
        assert result.is_ambiguous

    def test_empty_and_unknown(self, matcher):
        assert matcher.match("").tier is MeshMatchTier.UNMAPPED
        assert matcher.match(None).tier is MeshMatchTier.UNMAPPED
        assert matcher.match("xyzzy plugh").tier is MeshMatchTier.UNMAPPED


class TestBranches:
    def test_parse_ctis_therapeutic_areas(self):
        assert parse_branches(["Diseases [C] - Neoplasms [C04]"]) == ["C04"]
        assert parse_branches(["Diseases [C] - Neoplasms [C04]", "Diseases [C] - Nervous System Diseases [C10]"]) == [
            "C04", "C10"]
        assert parse_branches(["Diseases [C]", "", None]) == []

    def test_branch_only_fallback(self, matcher):
        assert matcher.match("something unknown", ["C04"]).tier is MeshMatchTier.BRANCH_ONLY

    def test_exact_outside_branch_is_kept_but_flagged(self, matcher):
        result = matcher.match("Ovarian cancer", ["C10"])
        assert result.tier is MeshMatchTier.ENTRY_TERM and result.outside_branch

    def test_branch_selects_the_mention_inside_it(self, matcher):
        result = matcher.match("ovarian cancer and type 2 diabetes", ["C18"])  # C18 = metabolic diseases
        assert (result.tier, result.mesh_ui) == (MeshMatchTier.TOKEN_MATCH, "D003924")

    def test_token_match_contradicting_branch_falls_back(self, matcher):
        result = matcher.match("metastatic ovarian cancer", ["C10"])  # C10 = nervous system
        assert result.tier is MeshMatchTier.BRANCH_ONLY

    def test_branch_prefers_candidate_inside(self, matcher):
        assert matcher.match("HER2-expressing cancers", ["C04"]).mesh_ui == "D009369"


class TestConditionRefs:
    def test_every_tier_produces_a_valid_condition_ref(self, matcher):
        cases = [
            ("Ovarian Neoplasms", ()),
            ("Ovarian cancer", ()),
            ("HER2-expressing cancers", ("C04",)),
            ("NA - healthy volunteers", ()),
            ("unknown thing", ("C04",)),
            ("unknown thing", ()),
        ]
        tiers = set()
        for text, branches in cases:
            ref = matcher.to_condition_ref(text, branches)
            assert isinstance(ref, ConditionRef)
            tiers.add(ref.match_tier)
        assert tiers == {
            MeshMatchTier.EXACT_TERM, MeshMatchTier.ENTRY_TERM, MeshMatchTier.TOKEN_MATCH,
            MeshMatchTier.NON_DISEASE, MeshMatchTier.BRANCH_ONLY, MeshMatchTier.UNMAPPED,
        }
        branch_ref = matcher.to_condition_ref("unknown thing", ["C04"])
        assert branch_ref.mesh_tree_numbers == ["C04"]

    def test_ctgov_derived(self, matcher):
        result = matcher.from_ctgov_ui("D010051")
        assert result.tier is MeshMatchTier.CTGOV_DERIVED
        assert result.to_condition_ref("Ovarian Cancer").mesh_ui == "D010051"
        assert matcher.from_ctgov_ui("D999999").tier is MeshMatchTier.UNMAPPED


# ── CLI (end to end) ───────────────────────────────────────────────────────
class TestCli:
    @pytest.fixture
    def built(self, tmp_path) -> Path:
        out = tmp_path / "mesh_index_2026.json.gz"
        assert main(["build", "--xml", str(FIXTURE), "--mesh-version", "2026", "--out", str(out)]) == 0
        return out

    def test_build_requires_version_when_not_in_name(self, tmp_path):
        copy = tmp_path / "sample.xml"
        shutil.copy(FIXTURE, copy)
        assert main(["build", "--xml", str(copy), "--out", str(tmp_path / "x.json.gz")]) == 2

    def test_info_and_match(self, built, capsys):
        assert main(["info", "--index", str(built)]) == 0
        assert json.loads(capsys.readouterr().out)["descriptor_count"] == 13
        assert main(["match", "--index", str(built), "--json", "--branch",
                     "Diseases [C] - Neoplasms [C04]", "HER2-expressing cancers"]) == 0
        line = json.loads(capsys.readouterr().out.strip())
        assert line["tier"] == "TOKEN_MATCH" and line["branches"] == ["C04"]

    def test_match_file(self, built, tmp_path):
        src, dst = tmp_path / "in.csv", tmp_path / "out.csv"
        src.write_text(
            "id,condition,therapeutic_area\n"
            "1,Ovarian Neoplasms,\n"
            "2,Participants with HER2-Expressing Cancers,Diseases [C] - Neoplasms [C04]\n"
            "3,NA - healthy volunteers,\n"
        )
        assert main(["match-file", "--index", str(built), "--input", str(src), "--output", str(dst),
                     "--branch-column", "therapeutic_area"]) == 0
        rows = list(csv.DictReader(dst.open()))
        assert [r["tier"] for r in rows] == ["EXACT_TERM", "TOKEN_MATCH", "NON_DISEASE"]
        assert rows[0]["id"] == "1"  # input columns preserved

    def test_match_file_missing_column(self, built, tmp_path):
        src = tmp_path / "in.csv"
        src.write_text("id,text\n1,x\n")
        assert main(["match-file", "--index", str(built), "--input", str(src),
                     "--output", str(tmp_path / "o.csv")]) == 2

    def test_validate_report(self, built, tmp_path):
        src, report = tmp_path / "pairs.csv", tmp_path / "report.json"
        src.write_text(
            "condition,expected_mesh_ui\n"
            "Ovarian cancer,D010051\n"
            "malignant tumours of the ovary,D010051\n"
            "NA - healthy volunteers,\n"
            "something unknown,D009369\n"
            "Ovarian cancer,Ovarian Neoplasms\n"
        )
        assert main(["validate", "--index", str(built), "--input", str(src), "--report", str(report)]) == 0
        data = json.loads(report.read_text())
        assert data["rows"] == 4  # last row's expected value is a descriptor NAME, resolved via the index
        assert data["tiers"]["ENTRY_TERM"] == {**data["tiers"]["ENTRY_TERM"], "n": 2, "precision": 1.0}
        token = data["tiers"]["TOKEN_MATCH"]
        assert token["precision"] == 0.0 and token["branch_agreement"] == 1.0  # Neoplasms vs Ovarian: same C04
        assert data["tiers"]["UNMAPPED"]["precision"] is None

    def test_missing_index_is_clean_error(self, tmp_path, capsys):
        assert main(["match", "--index", str(tmp_path / "none.json.gz"), "x"]) == 2
        assert "error:" in capsys.readouterr().err


# ── Curated abbreviations (real MeSH lacks NSCLC / ALL as entry terms) ─────
from site_intelligence.normalization.terminology import (  # noqa: E402
    AbbreviationRow,
    build_table,
    read_rows,
)


class TestAbbreviations:
    @pytest.fixture
    def custom(self, index) -> MeshMatcher:
        rows = [
            AbbreviationRow("OC", "Ovarian Neoplasms"),
            AbbreviationRow("CC", "Common Cold"),
            AbbreviationRow("XYZ", "Not A Real Descriptor"),
        ]
        return MeshMatcher(index, abbreviations=build_table(index, rows))

    def test_default_table_reads_and_resolves_names(self, index):
        rows = read_rows()
        assert {"NSCLC", "ALL", "AML", "T2DM"} <= {r.abbreviation for r in rows}
        table = build_table(index, rows)
        assert table.lookup("nsclc") == ("D002289",)
        assert table.lookup("all") == ("D054198",)
        assert any(r.abbreviation == "AML" for r in table.unresolved)  # name absent from the small fixture

    def test_unresolved_rows_are_ignored(self, index, custom):
        assert [r.abbreviation for r in custom.abbreviations.unresolved] == ["XYZ"]
        assert custom.match("XYZ").tier is MeshMatchTier.UNMAPPED

    def test_whole_text_abbreviation(self, custom):
        result = custom.match("OC")
        assert (result.tier, result.mesh_ui) == (MeshMatchTier.ABBREVIATION, "D010051")

    def test_abbreviation_when_no_phrase_matches(self, custom):
        result = custom.match("relapsed OC")
        assert (result.tier, result.mesh_ui) == (MeshMatchTier.ABBREVIATION, "D010051")

    def test_narrower_abbreviation_beats_generic_phrase(self, custom):
        result = custom.match("advanced OC tumours")  # phrase → Neoplasms (C04); OC → C04.588… (narrower)
        assert (result.tier, result.mesh_ui) == (MeshMatchTier.ABBREVIATION, "D010051")

    def test_unrelated_abbreviation_does_not_override_phrase(self, custom):
        result = custom.match("CC in patients with cancer")  # Common Cold is not beneath Neoplasms
        assert (result.tier, result.mesh_ui) == (MeshMatchTier.TOKEN_MATCH, "D009369")

    def test_lowercase_word_is_not_an_abbreviation(self, custom):
        assert custom.match("oc").tier is MeshMatchTier.ABBREVIATION  # whole text: unambiguous
        assert custom.match("an oc case").tier is MeshMatchTier.UNMAPPED  # inside text: needs capitals

    def test_abbreviation_condition_ref_is_valid(self, custom):
        ref = custom.to_condition_ref("relapsed OC")
        assert ref.match_tier is MeshMatchTier.ABBREVIATION and ref.mesh_ui == "D010051"

    def test_cli_abbreviations_report(self, tmp_path, capsys):
        out = tmp_path / "mesh_index_2026.json.gz"
        main(["build", "--xml", str(FIXTURE), "--mesh-version", "2026", "--out", str(out)])
        capsys.readouterr()
        assert main(["abbreviations", "--index", str(out)]) == 0
        report = capsys.readouterr().out
        assert "ok          NSCLC" in report and "UNRESOLVED  AML" in report


# ── Multi-condition text ───────────────────────────────────────────────────
class TestMatchAll:
    @pytest.fixture
    def m(self, index) -> MeshMatcher:
        rows = [AbbreviationRow("T2DM", "Diabetes Mellitus, Type 2"), AbbreviationRow("OC", "Ovarian Neoplasms")]
        return MeshMatcher(index, abbreviations=build_table(index, rows))

    @staticmethod
    def uis(results):
        return [r.mesh_ui for r in results]

    def test_abbreviation_plus_phrase(self, m):
        results = m.match_all("T2DM with obesity")
        assert set(self.uis(results)) == {"D003924", "D009765"}
        assert results[0].mesh_ui == m.match("T2DM with obesity").mesh_ui  # primary first

    def test_two_phrases(self, m):
        assert set(self.uis(m.match_all("ovarian cancer and type 2 diabetes"))) == {"D010051", "D003924"}

    def test_broader_mention_is_dropped(self, m):
        assert self.uis(m.match_all("Advanced OC tumours")) == ["D010051"]  # 'tumours' → Neoplasms is broader

    def test_branch_filters_secondary_mentions(self, m):
        assert self.uis(m.match_all("ovarian cancer and type 2 diabetes", ["C04"])) == ["D010051"]

    def test_single_concept_texts_return_one(self, m):
        for text in ("Ovarian Neoplasms", "T2DM", "NA - healthy volunteers", "", "xyzzy"):
            assert len(m.match_all(text)) == 1

    def test_no_duplicates_and_generic_words_ignored(self, m):
        results = m.match_all("obesity, Obesity and chronic disease")
        assert self.uis(results) == ["D009765"]

    def test_condition_refs(self, m):
        refs = m.to_condition_refs("T2DM with obesity")
        assert len(refs) == 2 and all(r.raw_text == "T2DM with obesity" for r in refs)

"""Step 7 — site entity resolution (built on real Barcelona variants) and the investigator schema."""
from __future__ import annotations

import copy
import json
import sqlite3
from collections import defaultdict

import pytest
from pydantic import ValidationError
from test_ctgov import CTGOV_DIR, FakeTransport  # noqa: E402

from site_intelligence.acquisition import CtgovClient
from site_intelligence.aggregation import AggregationRequest, Aggregator
from site_intelligence.delivery import InvestigatorOut, to_trial_detail
from site_intelligence.ingestion import IngestionPipeline
from site_intelligence.linkage import SiteNode, distinguishing_words, resolve_sites
from site_intelligence.linkage.cli import main as sites_cli
from site_intelligence.models import (
    Investigator,
    InvestigatorContact,
    InvestigatorRole,
    Registry,
    SiteResolution,
    SourceInvestigator,
    TimeWindow,
    make_provisional_site_id,
)
from site_intelligence.normalization.normalizer import normalize_record
from site_intelligence.normalization.site_names import site_name_key
from site_intelligence.registries.ctgov import CtgovAdapter
from site_intelligence.storage import RawPayload, SqliteTrialRepository

# ── layer 1: deterministic name key (real variants from the live database) ─
SAME_KEY = {
    "ace": ["Fundacio ACE", "Fundació ACE", "Fundación ACE", "Fundacion ACE", "Fundación ACE; Servicio de Neurología",
            "Fundació ACE ( Site 6003)", "Fundacio ACE /ID# 152643", "Fundacion ACE, Barcelona",
            "Fundación ACE Clinical Site"],
    "clinic": ["Hospital Clinic De Barcelona", "Hospital Clínic de Barcelona", "Hospital Clinic Barcelona",
               "Hosp Clinic de Barcelona", "HOSPITAL CLÍNIC DE BARCELONA ( Site 1609)",
               "Hospital Clinic de Barcelona /ID# 204519", "Hospital Clínic de Barcelona Site"],
    "provincial": ["Hospital Clínic I Provincial de Barcelona", "Hospital Clinic i Provincial; Servicio de Neurologia",
                   "Hospital Clinic i Provincial ( Site 6002)", "Hospital Clinico y Provincial"],
    "sant pau": ["Hospital De La Santa Creu I Sant Pau", "Hospital de la Santa Creu i Sant Pau ( Site 1204)",
                 "Hospital de la Santa Creu i Sant Pau; Servicio de Neurologia",
                 "Neurology (Memory Unit) - Hospital de la Santa Creu i Sant Pau", "Hosp. de La Santa Creu I Sant Pau",
                 "Hospital Santa Creu i Sant Pau", "Hospital de la Santa Creu i de Sant Pau"],
    "ace institute": ["Fundacio Ace Institut Catala De Neurociencies Aplicades",
                      "Fund. Ace-Inst. Cat. Neuroc. Aplicades",
                      "Fundació ACE, Institut Català de Neurociències Aplicades",
                      "Fundacia ACE - Institut Catala de Neurociencies Aplicadas"],
}


@pytest.mark.parametrize("group", sorted(SAME_KEY))
def test_variants_share_one_key(group):
    keys = {site_name_key(name, "barcelona").key for name in SAME_KEY[group]}
    assert len(keys) == 1, keys


def test_keys_keep_what_distinguishes():
    key = lambda name, city="madrid": site_name_key(name, city).key  # noqa: E731
    assert key("Hospital Universitario 12 De Octubre") == "12 hospital octubre university"  # number kept
    assert key("Hospital Universitario La Paz") != key("Hospital Universitario 12 De Octubre")
    assert key("Clinica IINA", "barcelona") == "clinic iina"
    assert key("Fundacion ACE Instituto Catalan de Neurociencias-Gran via de Carles III, 85 bis", "barcelona") == \
        "ace catalan foundation institute neuroscience"  # address cut at the street word
    assert key("Viamed Montecanal, Calle Franz Schubert 2", "zaragoza") == "montecanal viamed"


# ── layer 2: resolution within a city ──────────────────────────────────────
BARCELONA = [
    ("Hospital De La Santa Creu I Sant Pau", 23), ("Hospital Clinic De Barcelona", 10), ("Fundacio ACE", 9),
    ("Hospital Clínic I Provincial de Barcelona", 6), ("Fundacio Ace Institut Catala De Neurociencies Aplicades", 3),
    ("Sant Pau Biomedical Research Institute (IIB Sant Pau)", 1),
    ("Institut de Recerca de l'Hospital de la Santa Creu i Sant Pau - IIB Sant Pau", 1), ("Sant Pau Clinical Site", 1),
    ("Fundació Hospital de la Santa Creu i Sant Pau", 1), ("Research Institute Sant Pau", 1),
    ("Sant Pau Memory Clinic", 1), ("Ace Alzheimer Center Barcelona (Fundació ACE)", 1), ("Clinica IINA", 1),
    ("Hospital del Mar", 5), ("Hospital Universitari Vall d'Hebron", 8), ("Hospital Universitari de Bellvitge", 4),
    ("Hospital Quironsalud Barcelona", 3), ("Hospital Universitari Dexeus - Grupo Quironsalud", 2),
]
ELSEWHERE = [("Hospital Universitario Quironsalud Madrid", "madrid"), ("Hospital Quironsalud Valencia", "valencia"),
             ("Hospital Quironsalud Malaga", "malaga"), ("Hospital Sant Joan de Deu", "esplugues"),
             ("Hospital Universitari Sant Joan de Reus", "reus"), ("Hospital Provincial de Castellon", "castellon"),
             ("Hospital Provincial de Zamora", "zamora")]


def node(name, city="barcelona", links=1):
    key = site_name_key(name, city).key
    return SiteNode(make_provisional_site_id(key, None, f"ES|{city}"), f"ES|{city}", "ES", key, name, links)


@pytest.fixture
def nodes():
    return [node(n, links=links) for n, links in BARCELONA] + [node(n, c) for n, c in ELSEWHERE]


def groups(outcome, nodes):
    by = defaultdict(set)
    for n in nodes:
        by[outcome.canonical[n.site_id]].add(n.display_name)
    return list(by.values())


def group_of(outcome, nodes, name):
    target = next(n for n in nodes if n.display_name == name)
    return {n.display_name for n in nodes if outcome.canonical[n.site_id] == outcome.canonical[target.site_id]}


class TestResolution:
    def test_sant_pau_and_ace_collapse(self, nodes):
        out = resolve_sites(nodes)
        assert len(group_of(out, nodes, "Hospital De La Santa Creu I Sant Pau")) == 7  # every Sant Pau name
        assert group_of(out, nodes, "Fundacio ACE") == {
            "Fundacio ACE", "Fundacio Ace Institut Catala De Neurociencies Aplicades",
            "Ace Alzheimer Center Barcelona (Fundació ACE)"}

    def test_institute_link_label(self, nodes):
        out = resolve_sites(nodes)
        iib = next(n for n in nodes if n.display_name.startswith("Sant Pau Biomedical"))
        assert out.resolution[iib.site_id] is SiteResolution.AUTO_INSTITUTE
        ace = next(n for n in nodes if n.display_name == "Fundacio Ace Institut Catala De Neurociencies Aplicades")
        assert out.resolution[ace.site_id] is SiteResolution.AUTO_NAME  # its own legal name, not an institute link

    def test_canonical_is_the_most_used_record(self, nodes):
        out = resolve_sites(nodes)
        sant_pau = next(n for n in nodes if n.display_name == "Hospital De La Santa Creu I Sant Pau")
        assert out.canonical[sant_pau.site_id] == sant_pau.site_id
        assert out.resolution[sant_pau.site_id] is SiteResolution.SELF

    def test_safeguards(self, nodes):
        out = resolve_sites(nodes)
        assert group_of(out, nodes, "Clinica IINA") == {"Clinica IINA"}
        assert group_of(out, nodes, "Hospital Quironsalud Barcelona") == {"Hospital Quironsalud Barcelona"}  # chain
        assert group_of(out, nodes, "Hospital Clinic De Barcelona") == {"Hospital Clinic De Barcelona"}
        reasons = {(c.key_a, c.key_b): c.reason for c in out.candidates}
        assert len(out.candidates) == 2  # Clínic vs Clínic i Provincial · Dexeus vs Quirónsalud — nothing else
        assert any("provincial" in r for r in reasons.values())

    def test_chain_brand_is_not_distinguishing(self, nodes):
        words = distinguishing_words(nodes)["ES"]
        assert {"pau", "ace", "creu", "iina"} <= words
        assert "quironsalud" not in words and "provincial" not in words

    def test_merges_stay_within_a_city(self):
        a, b = node("Fundacio ACE", "barcelona"), node("Fundacio ACE", "girona")
        assert resolve_sites([a, b]).canonical_count == 2

    def test_decisions_by_name_key(self, nodes):
        clinic = next(n for n in nodes if n.display_name == "Hospital Clinic De Barcelona")
        provincial = next(n for n in nodes if n.display_name.startswith("Hospital Clínic I Provincial"))
        iib = next(n for n in nodes if n.display_name.startswith("Sant Pau Biomedical"))
        sant_pau = next(n for n in nodes if n.display_name == "Hospital De La Santa Creu I Sant Pau")
        decisions = {tuple(["ES|barcelona", *sorted((clinic.name_key, provincial.name_key))]): "APPROVE",
                     tuple(["ES|barcelona", *sorted((iib.name_key, sant_pau.name_key))]): "REJECT"}
        out = resolve_sites(nodes, decisions)
        assert out.canonical[clinic.site_id] == out.canonical[provincial.site_id]
        assert SiteResolution.MANUAL in {out.resolution[clinic.site_id], out.resolution[provincial.site_id]}
        assert len(out.candidates) == 1
        # a re-keyed node (e.g. after a normaliser change) still carries the decision via its name key
        renamed = [SiteNode("site_" + "f" * 16, n.city_key, n.country_iso, n.name_key, n.display_name, n.links)
                   if n is clinic else n for n in nodes]
        again = resolve_sites(renamed, decisions)
        assert again.canonical["site_" + "f" * 16] == again.canonical[provincial.site_id]


# ── end to end: ingestion → resolution → aggregation ───────────────────────
VARIANTS = ["Fundació ACE", "Fundacio ACE ( Site 1206)", "Fundacio Ace Institut Catala De Neurociencies Aplicades",
            "Hospital Clinic De Barcelona", "Hospital Clínic I Provincial de Barcelona"]


def _variant_trials():
    base = json.loads((CTGOV_DIR / "NCT05655195.json").read_text())
    for i, facility in enumerate(VARIANTS):
        record = copy.deepcopy(base)
        record["protocolSection"]["identificationModule"]["nctId"] = f"NCT0900000{i}"
        record["protocolSection"]["contactsLocationsModule"]["locations"] = [
            {"facility": facility, "city": "Barcelona", "country": "Spain", "status": "RECRUITING"}]
        yield record


@pytest.fixture
def repo(tmp_path):
    repo = SqliteTrialRepository(tmp_path / "s.sqlite3")
    adapter = CtgovAdapter(CtgovClient(FakeTransport()))
    payloads = [adapter._payload(r) for r in _variant_trials()]
    summary = IngestionPipeline(repo, adapter).run(payloads)
    assert summary.sites is not None
    return repo


def test_pipeline_resolves_and_aggregation_counts_canonical_sites(repo):
    result = Aggregator(repo).build(AggregationRequest(countries=("ES",), window=TimeWindow(mode="NONE")))
    by_name = {s.name: s for s in result.sites.values()}
    ace = next(s for name, s in by_name.items() if "ACE" in name or "Ace" in name)
    assert (ace.trials_all_time, len(ace.variants)) == (3, 2)  # 3 trials, 2 site records (layer 1 merged one)
    assert len(result.sites) == 3  # ACE · Hospital Clínic · Hospital Clínic i Provincial (awaiting review)


class TestSitesCli:
    def test_review_approve_show_reject(self, repo, capsys):
        db = str(repo.path)
        assert sites_cli(["--db", db, "review", "--country", "ES"]) == 0
        out = capsys.readouterr().out
        assert "provincial" in out
        clinic, provincial = repo.site_candidates(country_iso="ES")[0].site_a, repo.site_candidates()[0].site_b
        assert sites_cli(["--db", db, "approve", clinic, provincial, "--note", "same hospital"]) == 0
        assert "0 pairs to review" in capsys.readouterr().out
        assert sites_cli(["--db", db, "show", clinic]) == 0
        assert "2 record(s)" in capsys.readouterr().out
        assert sites_cli(["--db", db, "reject", clinic, provincial]) == 0
        assert "≠" in capsys.readouterr().out
        assert sites_cli(["--db", db, "merged", "--country", "ES"]) == 0
        assert sites_cli(["--db", db, "approve", clinic, "site_0000000000000000"]) == 2

    def test_decisions_survive_reprocess(self, repo, capsys):
        c = repo.site_candidates()[0]
        rows = {r.site_id: r for r in repo.site_rows([c.site_a, c.site_b])}
        repo.record_site_decision(c.city_key, rows[c.site_a].name_key, rows[c.site_b].name_key, "APPROVE")
        adapter = CtgovAdapter(CtgovClient(FakeTransport()))
        IngestionPipeline(repo, adapter).run(repo.iter_latest_raw(Registry.CTGOV))
        rows = {r.site_id: r for r in repo.site_rows([c.site_a, c.site_b])}
        assert rows[c.site_a].canonical_site_id == rows[c.site_b].canonical_site_id


# ── investigator schema (extraction comes later) ───────────────────────────
class TestInvestigators:
    def test_model_rules(self):
        Investigator(ordinal=0, name="Dr A", name_key="dr a", orcid="0000-0002-1825-0097")
        with pytest.raises(ValidationError):
            Investigator(ordinal=0, name="Dr A", name_key="dr a", orcid="1234")
        with pytest.raises(ValidationError):
            Investigator(ordinal=0, name="Dr A", name_key="dr a", site_id="not-a-site")

    def test_normaliser_never_copies_contacts(self):
        adapter = CtgovAdapter()
        record = json.loads((CTGOV_DIR / "NCT05655195.json").read_text())
        raw = RawPayload.from_json(record, registry=Registry.CTGOV, registry_id="NCT05655195", source_url="x",
                                   channel="test", adapter_version="1")
        source = adapter.extract(record, raw).model_copy(update={"investigators": [
            SourceInvestigator(name_raw="Dr  Jane Doe", role_raw="Principal Investigator", location_ordinal=0,
                               email_raw="jane@example.org", phone_raw="+1 555 0100")]})
        trial = normalize_record(source, adapter.vocabulary, adapter_version="1").trial
        inv = trial.investigators[0]
        assert (inv.name, inv.role, inv.contact) == ("Dr Jane Doe", InvestigatorRole.PRINCIPAL_INVESTIGATOR, None)
        assert inv.site_id == trial.locations[0].site_id
        assert "jane@example.org" not in trial.model_dump_json()
        detail = to_trial_detail(trial).model_dump(mode="json", by_alias=True)
        assert detail["investigators"] == [{"name": "Dr Jane Doe", "role": "PRINCIPAL_INVESTIGATOR",
                                            "affiliation": None, "siteId": inv.site_id, "orcid": None}]

    def test_contract_and_table_have_no_contact_fields(self, repo):
        assert "contact" not in InvestigatorOut.model_fields and "email" not in InvestigatorOut.model_fields
        columns = {r[1] for r in sqlite3.connect(repo.path).execute("PRAGMA table_info(trial_investigator)")}
        assert not columns & {"email", "phone", "contact"}
        assert InvestigatorContact().email is None  # the schema slot exists for a future, approved use


def test_blocking_matches_exhaustive_comparison(monkeypatch):
    """Blocking is an optimisation only: it must give exactly the exhaustive result."""
    import random
    from itertools import combinations

    from site_intelligence.linkage import site_resolution as sr

    rng = random.Random(7)
    vocab = [f"w{i}" for i in range(400)] + ["hospital", "clinic", "research institute", "university"]
    nodes = []
    for i in range(600):
        name = " ".join(rng.sample(vocab, rng.randint(1, 4)))
        city = rng.choice(["new york", "boston", "chicago"])
        nodes.append(SiteNode(
            make_provisional_site_id(f"{name} {i}", None, f"US|{city}"), f"US|{city}", "US",
            site_name_key(name, city).key, name, rng.randint(1, 9)))
    blocked = resolve_sites(nodes)
    monkeypatch.setattr(sr, "_blocked_pairs",
                        lambda members, distinct: combinations(sorted(members, key=lambda n: n.site_id), 2))
    exhaustive = resolve_sites(nodes)
    assert blocked.canonical == exhaustive.canonical
    assert {(c.site_a, c.site_b) for c in blocked.candidates} == {(c.site_a, c.site_b) for c in exhaustive.candidates}


# ── refinements from the first real review queue (Spain) ──────────────────
class TestReviewQueueRefinements:
    def test_city_aliases_unify_city_keys(self):
        from site_intelligence.normalization.geography import normalize_city
        assert normalize_city("Sevilla", "ES") == normalize_city("Seville", "ES") == "seville"
        assert normalize_city("Donostia / San Sebastian", "ES") == "san sebastian"
        assert normalize_city("München", "DE") == "munich"
        assert normalize_city("Valencia", "VE") == "valencia"  # aliases are country-scoped

    @pytest.mark.parametrize(("a", "b", "city"), [
        ("Hospital Universitario de Salamanca #656", "Hospital Universitario de Salamanca /ID# 249101", "salamanca"),
        ("Fundacion CITA Alzheimer Fundazioa /ID# 152645", "Fundación CITA-alzheimer Findazioa", "san sebastian"),
    ])
    def test_new_layer1_rules(self, a, b, city):
        assert site_name_key(a, city).key == site_name_key(b, city).key

    def test_addresses_postcodes_and_faculties_are_not_distinguishing(self):
        key = site_name_key("Av. de Sánchez Pizjuán, s/n, 41009 Sevilla Facultad de Medicina . Universidad de Sevilla",
                            "seville")
        # a generic-only name keeps its city in the key (identity protection); nothing else survives
        assert set(key.tokens) - {"sevilla"} == {"facultad", "medical", "university"}
        assert site_name_key("Hospital Universitario 12 De Octubre", "madrid").tokens[0] == "12"  # short numbers stay

    def test_descriptive_words_merge_but_institution_kinds_do_not(self):
        def n(name, city, links=1):
            key = site_name_key(name, city).key
            return SiteNode(make_provisional_site_id(key, None, f"ES|{city}"), f"ES|{city}", "ES", key, name, links)
        cita = [n("Fundación CITA Alzheimer", "san sebastian"), n("Fundación CITA", "san sebastian")]
        juan = [n("Hospital San Juan", "alicante"), n("Clinica San Juan", "alicante")]
        out = resolve_sites(cita + juan)
        assert out.canonical[cita[0].site_id] == out.canonical[cita[1].site_id]
        assert out.canonical[juan[0].site_id] != out.canonical[juan[1].site_id]
        assert any("different kind" in c.reason for c in out.candidates)

    def test_display_names_are_cleaned(self):
        from site_intelligence.normalization.site_names import clean_display_name
        assert clean_display_name("Hospital Mutua De Terrasa; Servicio de Neurologia") == "Hospital Mutua De Terrasa"
        assert clean_display_name("HOSPITAL CLÍNIC DE BARCELONA ( Site 1609)") == "HOSPITAL CLÍNIC DE BARCELONA"
        assert clean_display_name("Fundacio ACE /ID# 152643") == "Fundacio ACE"

    def test_review_queue_is_sorted_by_impact(self, repo, capsys):
        assert sites_cli(["--db", str(repo.path), "review", "--min-links", "1000"]) == 0
        assert "0 pair(s) to review" in capsys.readouterr().out


# ── Step 7.2: stable identities ────────────────────────────────────────────
class TestStableIdentities:
    @pytest.mark.parametrize(("a", "b", "city", "country"), [
        ("Bradenton Research Center", "Bradenton Research Center, Inc.", "bradenton", "US"),
        ("Senior Adults Specialty Research", "Senior Adult Specialty Research", "austin", "US"),
        ("The Cognitive and Research Center of NJ", "The Cognitive Research Center of New Jersey", "springfield", "US"),
        ("University of California, San Francisco (UCSF)", "University of California, San Francisco",
         "san francisco", "US"),
        ("University of California San Francisco (PARENT)", "University of California, San Francisco",
         "san francisco", "US"),
        ("Hospital Universitario Dr. Peset", "Hospital Universitario Doctor Peset", "valencia", "ES"),
        ("Policlinica Gipuzkoa S.A.", "Policlínica Gipuzkoa", "san sebastian", "ES"),
    ])
    def test_new_rules_give_one_key(self, a, b, city, country):
        assert site_name_key(a, city, country).key == site_name_key(b, city, country).key

    def test_city_identity_is_kept_when_the_rest_is_generic(self):
        ucla = site_name_key("University of California, Los Angeles", "los angeles", "US").key
        uc = site_name_key("University of California", "los angeles", "US").key
        nyu = site_name_key("New York University Medical Center", "new york", "US").key
        assert ucla != uc and "angele" in ucla
        assert "york" in nyu and nyu != site_name_key("University Medical Center", "new york", "US").key
        # names with their own identity still drop the city: "Fundacio ACE, Barcelona" ≡ "Fundacio ACE"
        with_city = site_name_key("Fundacio ACE, Barcelona", "barcelona").key
        assert with_city == site_name_key("Fundacio ACE", "barcelona").key

    def test_matching_ignores_the_own_city_but_keys_do_not(self):
        a = SiteNode("site_" + "1" * 16, "ES|barcelona", "ES",
                     site_name_key("Hospital Clinic de Barcelona", "barcelona").key, "A", 22)
        b = SiteNode("site_" + "2" * 16, "ES|barcelona", "ES",
                     site_name_key("Hospital Clinic i Provincial", "barcelona").key, "B", 16)
        assert a.name_key != b.name_key and "barcelona" not in a.words
        out = resolve_sites([a, b])
        assert len(out.candidates) == 1 and "provincial" in out.candidates[0].reason

    def test_decisions_survive_a_rule_change(self, tmp_path):
        """A v4 database with a decision on OLD keys: migration 0005 backfills names; the decision still applies."""
        from site_intelligence.linkage.site_resolution import current_decisions
        from site_intelligence.storage import connect, migrate
        from site_intelligence.storage.database import MIGRATIONS_DIR

        old_dir = tmp_path / "m"
        old_dir.mkdir()
        for f in sorted(MIGRATIONS_DIR.glob("000[1-4]_*.sql")):
            (old_dir / f.name).write_text(f.read_text())
        db = tmp_path / "v4.sqlite3"
        conn = connect(db)
        migrate(conn, old_dir)
        conn.executemany("INSERT INTO site (site_id, display_name, city_normalized, country_iso, city_key, name_key, "
                         "created_at, updated_at) VALUES (?, ?, 'x', 'ES', 'ES|valencia', ?, 'n', 'n')",
                         [("site_" + "a" * 16, "Hospital Universitario Dr. Peset", "OLD dr hospital peset"),
                          ("site_" + "b" * 16, "Hospital Universitario Doctor Peset", "OLD doctor hospital peset"),
                          ("site_" + "c" * 16, "Hospital Clinico Universitario", "OLD clinic hospital"),
                          ("site_" + "d" * 16, "Hospital La Fe", "OLD fe hospital")])
        conn.execute("INSERT INTO site_merge_decision (city_key, key_a, key_b, decision, decided_at) VALUES "
                     "('ES|valencia', 'OLD clinic hospital', 'OLD fe hospital', 'REJECT', 'now')")
        conn.close()

        repo = SqliteTrialRepository(db)  # applies 0005 and backfills names
        rows = repo.site_decision_rows()
        assert (rows[0].name_a, rows[0].name_b) == ("Hospital Clinico Universitario", "Hospital La Fe")
        keys = current_decisions(rows)
        new_a = site_name_key("Hospital Clinico Universitario", "valencia", "ES").key
        new_b = site_name_key("Hospital La Fe", "valencia", "ES").key
        assert keys == {tuple(["ES|valencia", *sorted((new_a, new_b))]): "REJECT"}  # re-keyed under new rules

    def test_cli_records_names_and_says_rejected(self, repo, capsys):
        c = repo.site_candidates()[0]
        assert sites_cli(["--db", str(repo.path), "reject", c.site_a, c.site_b]) == 0
        assert "rejected:" in capsys.readouterr().out
        assert all(r.name_a and r.name_b for r in repo.site_decision_rows())
        assert sites_cli(["--db", str(repo.path), "merged"]) == 0
        assert "site_" in capsys.readouterr().out

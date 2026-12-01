"""The demo seeder must be obviously demo, and must refuse the production database."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import seed_prevalence as seeder  # noqa: E402

from site_intelligence.epidemiology.query import prevalence_for  # noqa: E402
from site_intelligence.storage.sqlite_repository import SqliteTrialRepository  # noqa: E402


@pytest.fixture()
def repo(tmp_path) -> SqliteTrialRepository:
    repo = SqliteTrialRepository(tmp_path / "demo.sqlite3")
    seeder.seed(repo, ["D003920"])
    return repo


def test_both_sources_are_staged_with_licences(repo) -> None:
    sources = {s.source_id: s for s in repo.prevalence_sources()}
    assert set(sources) == {"WHO_GHE_DEMO", "IHME_GBD_DEMO"}
    assert all(s.licence for s in sources.values())


def test_every_licence_says_it_is_demo_data(repo) -> None:
    """The badge is the last line of defence against a reader trusting these numbers."""
    assert all("DEMO DATA" in s.licence for s in repo.prevalence_sources())


def test_every_mapping_is_signed_as_unreviewed(repo) -> None:
    mappings = repo.cause_mappings("D003920")
    assert mappings
    assert all(m.decided_by == seeder.DEMO_MARK for m in mappings)
    assert all(m.cause_code.startswith("DEMO_") for m in mappings)


def test_the_requested_countries_are_shadeable(repo) -> None:
    """A RATE_PER_100K metric carries a derived percentage; NUMBER would not shade."""
    answer = prevalence_for(repo, "D003920", ("US", "IN", "ES", "DE", "FR"))
    who = next(b for b in answer.blocks if b.source.source_id == "WHO_GHE_DEMO")
    assert {e.country_iso for e in who.estimates} == {"US", "IN", "ES", "DE", "FR"}
    assert all(e.metric == "RATE_PER_100K" and e.prevalence_pct is not None
               for e in who.estimates)


def test_the_published_baseline_rates_are_staged(repo) -> None:
    who = next(b for b in prevalence_for(repo, "D003920", ("US", "IN")).blocks
               if b.source.source_id == "WHO_GHE_DEMO")
    rates = {e.country_iso: e.value for e in who.estimates}
    assert rates == {"US": 1340.0, "IN": 950.0}


def test_latest_vintage_wins(repo) -> None:
    who = next(b for b in prevalence_for(repo, "D003920", ("US",)).blocks
               if b.source.source_id == "WHO_GHE_DEMO")
    assert [e.year for e in who.estimates] == [2021]


def test_the_two_sources_disagree_on_purpose(repo) -> None:
    """Averaging them would hide exactly the uncertainty the panel exists to show."""
    values = {b.source.source_id: b.estimates[0].value
              for b in prevalence_for(repo, "D003920", ("US",)).blocks}
    assert values["WHO_GHE_DEMO"] != values["IHME_GBD_DEMO"]


def test_clear_removes_only_demo_rows(repo) -> None:
    seeder.clear(repo)
    assert repo.prevalence_sources() == []
    assert repo.cause_mappings("D003920") == []


def test_seeding_is_idempotent(repo) -> None:
    seeder.seed(repo, ["D003920"])
    who = next(b for b in prevalence_for(repo, "D003920", ("US",)).blocks
               if b.source.source_id == "WHO_GHE_DEMO")
    assert len(who.estimates) == 1


def test_the_production_database_is_refused(tmp_path, monkeypatch) -> None:
    configured = tmp_path / "prod.sqlite3"
    SqliteTrialRepository(configured)
    monkeypatch.setattr(seeder, "resolve_db_path", lambda: configured)
    assert seeder.main(["--db", str(configured)]) == 2
    assert seeder.main(["--db", str(configured), "--force"]) == 0

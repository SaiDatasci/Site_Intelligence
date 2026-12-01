from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import HASH, RETRIEVED, named_location  # noqa: E402

from site_intelligence.models import (
    CanonicalPhase,
    EndReason,
    Lifecycle,
    LocationClass,
    MaskingReason,
    Provenance,
    RecruitingNow,
    Registry,
    SecondaryId,
    SecondaryIdType,
    StatusFacets,
    TrialLocation,
    TrialRecord,
)
from site_intelligence.storage import (
    BatchResult,
    MigrationError,
    QualityIssue,
    RawPayload,
    RunStatus,
    SqliteTrialRepository,
    UpsertOutcome,
    connect,
    migrate,
    schema_version,
)
from site_intelligence.storage.__main__ import main as storage_cli
from site_intelligence.storage.database import discover_migrations


@pytest.fixture
def repo(tmp_path) -> SqliteTrialRepository:
    return SqliteTrialRepository(tmp_path / "si.sqlite3")


@pytest.fixture
def ctis_full(ctis_trial, masked_location) -> TrialRecord:
    """Real CTIS profile + one masked, one country-only and one unplaceable location."""
    data = ctis_trial.model_dump()
    data["locations"] += [
        masked_location.model_dump(),
        TrialLocation(ordinal=8, location_class=LocationClass.COUNTRY_ONLY,
                      masking_reason=MaskingReason.NOT_PROVIDED_BY_REGISTRY, country_iso="CN").model_dump(),
        TrialLocation(ordinal=9, location_class=LocationClass.UNPLACEABLE,
                      masking_reason=MaskingReason.EMPTY_NAME).model_dump(),
    ]
    return TrialRecord(**data)


@pytest.fixture
def ctgov_trial() -> TrialRecord:
    """The same study as registered on ClinicalTrials.gov, with location-level statuses."""
    recruiting = StatusFacets(raw="RECRUITING", recruiting_now=RecruitingNow.YES,
                              lifecycle=Lifecycle.ONGOING, end_reason=EndReason.NOT_APPLICABLE)
    not_recruiting = StatusFacets(raw="ACTIVE_NOT_RECRUITING", recruiting_now=RecruitingNow.NO,
                                  lifecycle=Lifecycle.ONGOING, end_reason=EndReason.NOT_APPLICABLE)
    return TrialRecord(
        provenance=Provenance(
            registry=Registry.CTGOV, registry_id="NCT05356741", channel="ctgov_api_v2",
            source_url="https://clinicaltrials.gov/api/v2/studies/NCT05356741",
            retrieved_at=RETRIEVED, adapter_version="0.1.0", raw_payload_hash=HASH,
        ),
        normalizer_version="0.1.0",
        title="VIR-5818 in HER2-expressing cancers",
        status=recruiting,
        phases=[CanonicalPhase.PHASE1],
        secondary_ids=[SecondaryId(id_type=SecondaryIdType.EU_CT, value="2024-516010-38-00")],
        locations=[
            named_location(0, "M D Anderson Cancer Center", "1515 Holcombe Blvd", "Houston", "US", status=recruiting),
            named_location(1, "Houston Methodist", "6565 Fannin St", "Houston", "US", status=not_recruiting),
            named_location(2, "Sarah Cannon", "250 25th Ave N", "Nashville", "US", status=not_recruiting),
        ],
    )


# ── Migrations ─────────────────────────────────────────────────────────────
class TestMigrations:
    def test_fresh_database_and_idempotence(self, tmp_path):
        conn = connect(tmp_path / "a.sqlite3")
        assert [m.version for m in migrate(conn)] == [1, 2, 3, 4, 5, 6, 7, 8]
        assert migrate(conn) == []
        assert schema_version(conn) == 8
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        conn.close()

    def test_modified_migration_is_refused(self, tmp_path):
        conn = connect(tmp_path / "a.sqlite3")
        migrate(conn)
        conn.execute("UPDATE schema_migrations SET checksum = 'tampered' WHERE version = 1")
        with pytest.raises(MigrationError, match="modified"):
            migrate(conn)
        conn.close()

    def test_unknown_applied_version_is_refused(self, tmp_path):
        conn = connect(tmp_path / "a.sqlite3")
        migrate(conn)
        conn.execute("INSERT INTO schema_migrations VALUES (99, 'future', 'x', 'now')")
        with pytest.raises(MigrationError, match="does not know"):
            migrate(conn)
        conn.close()

    def test_failing_migration_rolls_back_completely(self, tmp_path):
        mig = tmp_path / "migs"
        mig.mkdir()
        (mig / "0001_ok.sql").write_text("CREATE TABLE a (x INTEGER);")
        (mig / "0002_bad.sql").write_text("CREATE TABLE b (y INTEGER);\nTHIS IS NOT SQL;")
        conn = connect(tmp_path / "a.sqlite3")
        with pytest.raises(MigrationError, match="0002_bad"):
            migrate(conn, mig)
        assert schema_version(conn) == 1
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "a" in tables and "b" not in tables
        conn.close()

    @pytest.mark.parametrize(
        ("files", "message"),
        [({"1_bad_name.sql": ""}, "badly named"), ({"0001_a.sql": "", "0003_c.sql": ""}, "contiguous")],
    )
    def test_migration_file_rules(self, tmp_path, files, message):
        for name, sql in files.items():
            (tmp_path / name).write_text(sql)
        with pytest.raises(MigrationError, match=message):
            discover_migrations(tmp_path)

    def test_repository_refuses_unmigrated_db_when_asked(self, tmp_path):
        with pytest.raises(MigrationError, match="init"):
            SqliteTrialRepository(tmp_path / "empty.sqlite3", migrate_on_open=False)

    def test_memory_path_rejected(self):
        with pytest.raises(ValueError):
            SqliteTrialRepository(":memory:")


# ── Canonical writes and reads ─────────────────────────────────────────────
class TestTrialWrites:
    def test_round_trip_is_exact(self, repo, ctis_full):
        assert repo.upsert_trial(ctis_full) is UpsertOutcome.NEW
        assert repo.get_trial(ctis_full.trial_uid) == ctis_full
        assert repo.get_trial("CTIS:2099-500000-00-00") is None

    def test_unchanged_content_only_refreshes_retrieved_at(self, repo, ctis_full):
        repo.upsert_trial(ctis_full)
        later = RETRIEVED + timedelta(days=1)
        refetched = TrialRecord(**{**ctis_full.model_dump(),
                                   "provenance": {**ctis_full.provenance.model_dump(), "retrieved_at": later}})
        assert repo.upsert_trial(refetched) is UpsertOutcome.UNCHANGED
        assert repo.get_trial(ctis_full.trial_uid).provenance.retrieved_at == later

    def test_changed_content_replaces_projections(self, repo, ctis_full):
        repo.upsert_trial(ctis_full)
        data = ctis_full.model_dump()
        data["title"] = "Amended title"
        data["locations"] = [loc for loc in data["locations"] if loc["ordinal"] != 0]  # drop Villejuif
        assert repo.upsert_trial(TrialRecord(**data)) is UpsertOutcome.UPDATED
        assert repo.get_trial(ctis_full.trial_uid).title == "Amended title"
        assert "FR|villejuif" not in {r.city_key for r in repo.area_trials()}
        assert repo.stats()["counts"]["trial_location"] == 6

    def test_sites_are_distinct_per_city(self, repo, ctis_full):
        repo.upsert_trial(ctis_full)
        assert repo.stats()["counts"]["site"] == 4  # Navarra Pamplona ≠ Navarra Madrid; masked never a site

    def test_identifier_lookup_links_registrations(self, repo, ctis_full, ctgov_trial):
        repo.upsert_trials([ctis_full, ctgov_trial])
        both = ["CTGOV:NCT05356741", "CTIS:2024-516010-38-00"]
        assert repo.trial_uids_for_identifier(SecondaryIdType.NCT, "nct05356741") == both
        assert repo.trial_uids_for_identifier(SecondaryIdType.EU_CT, "2024-516010-38-00") == both
        assert repo.trial_uids_for_identifier(SecondaryIdType.EUDRACT, "2021-004731-91") == [both[1]]

    def test_batch_isolates_failures(self, repo, ctis_full, ctgov_trial, monkeypatch):
        original = repo._write_trial

        def flaky(conn, trial):
            if trial.registry is Registry.CTGOV:
                original(conn, trial)  # write some rows first, so a partial write would be visible
                raise RuntimeError("simulated failure")
            return original(conn, trial)

        monkeypatch.setattr(repo, "_write_trial", flaky)
        result = repo.upsert_trials([ctgov_trial, ctis_full])
        assert (result.new, len(result.failed)) == (1, 1)
        assert result.failed[0][0] == "CTGOV:NCT05356741"
        assert repo.get_trial("CTGOV:NCT05356741") is None
        assert repo.trial_uids_for_identifier(SecondaryIdType.EU_CT, "2024-516010-38-00") == [ctis_full.trial_uid]
        assert repo.get_trial(ctis_full.trial_uid) == ctis_full

    def test_database_foreign_keys_hold(self, repo, ctis_full, ctgov_trial):
        repo.upsert_trials([ctis_full, ctgov_trial])
        conn = connect(repo.path)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        conn.close()


# ── Area layer ─────────────────────────────────────────────────────────────
class TestAreaRows:
    def test_one_row_per_city_per_trial(self, repo, ctis_full):
        repo.upsert_trial(ctis_full)
        rows = {r.city_key: r for r in repo.area_trials()}
        assert set(rows) == {"FR|villejuif", "ES|pamplona", "ES|madrid", "PT|porto", "DE|munich", "CN|__unspecified__"}
        assert (rows["DE|munich"].masked_location_count, rows["DE|munich"].named_location_count) == (1, 0)
        assert rows["CN|__unspecified__"].country_only_location_count == 1
        assert rows["ES|madrid"].phases == ("PHASE1",)
        assert rows["ES|madrid"].lead_sponsor_key == "vir biotechnology"

    def test_recruiting_evidence_hierarchy(self, repo, ctis_full, ctgov_trial):
        repo.upsert_trials([ctis_full, ctgov_trial])
        rows = {(r.trial_uid, r.city_key): r for r in repo.area_trials()}
        ctis, ctgov = ctis_full.trial_uid, ctgov_trial.trial_uid
        # CTIS has no location statuses → per-country status (Spain recruiting)
        madrid = rows[(ctis, "ES|madrid")]
        assert (madrid.recruiting_source, madrid.recruiting_now) == ("COUNTRY", "YES")
        # no country status for Germany → trial status
        assert rows[(ctis, "DE|munich")].recruiting_source == "TRIAL"
        # CT.gov: one Houston site recruiting → city recruiting from location evidence
        assert (rows[(ctgov, "US|houston")].recruiting_source, rows[(ctgov, "US|houston")].recruiting_now) == (
            "LOCATION", "YES")
        # Nashville: every location known not recruiting
        assert (rows[(ctgov, "US|nashville")].recruiting_now, rows[(ctgov, "US|nashville")].recruiting_source) == (
            "NO", "LOCATION")

    def test_filters(self, repo, ctis_full, ctgov_trial):
        repo.upsert_trials([ctis_full, ctgov_trial])
        assert {r.city_key for r in repo.area_trials(country_iso="es")} == {"ES|pamplona", "ES|madrid"}
        assert len(repo.area_trials(city_key="US|houston")) == 1


# ── Raw layer ──────────────────────────────────────────────────────────────
class TestRaw:
    def test_dedupe_by_canonical_content(self, repo):
        kw = dict(registry=Registry.CTIS, registry_id="2024-516010-38-00",
                  source_url="https://example", channel="ctis_public_api", adapter_version="0.1.0")
        first = RawPayload.from_json({"b": 1, "a": [1, 2]}, **kw)
        same = RawPayload.from_json({"a": [1, 2], "b": 1}, **kw)
        assert first.payload_hash == same.payload_hash
        assert repo.store_raw(first) is True
        assert repo.store_raw(same) is False
        newer = RawPayload.from_json({"a": [1, 2, 3]}, fetched_at=datetime.now(UTC) + timedelta(hours=1), **kw)
        assert repo.store_raw(newer) is True
        assert repo.load_raw(Registry.CTIS, "2024-516010-38-00") == {"a": [1, 2, 3]}
        assert repo.load_raw(Registry.CTGOV, "NCT00000000") is None


# ── Operations ─────────────────────────────────────────────────────────────
class TestRuns:
    def test_watermark_only_advances_on_success(self, repo):
        run = repo.start_run(Registry.CTGOV)
        assert (run.status, run.watermark_before) == ("RUNNING", None)
        done = repo.finish_run(run.run_id, status=RunStatus.SUCCEEDED, watermark_after="2026-10-20",
                               fetched=3, batch=BatchResult(new=2, unchanged=1))
        assert (done.records_new, done.records_unchanged, done.records_fetched) == (2, 1, 3)
        assert repo.last_watermark(Registry.CTGOV) == "2026-10-20"

        failed = repo.start_run(Registry.CTGOV)
        assert failed.watermark_before == "2026-10-20"
        repo.finish_run(failed.run_id, status=RunStatus.FAILED, watermark_after="2026-10-22", error_summary="timeout")
        assert repo.last_watermark(Registry.CTGOV) == "2026-10-20"
        assert repo.last_watermark(Registry.CTIS) is None

    def test_finish_rules(self, repo):
        run = repo.start_run(Registry.CTIS)
        with pytest.raises(ValueError):
            repo.finish_run(run.run_id, status=RunStatus.RUNNING)
        repo.finish_run(run.run_id, status=RunStatus.SUCCEEDED)
        with pytest.raises(ValueError, match="already finished"):
            repo.finish_run(run.run_id, status=RunStatus.SUCCEEDED)

    def test_issues_and_stats(self, repo, ctis_full):
        run = repo.start_run(Registry.CTIS)
        repo.record_issue(QualityIssue(registry=Registry.CTIS, issue_type="CITY_UNMATCHED",
                                       registry_id="2024-516010-38-00", field="locations[3].city",
                                       detail="Amesterdam"), run_id=run.run_id)
        repo.upsert_trial(ctis_full)
        stats = repo.stats()
        assert stats["counts"]["data_quality_issue"] == 1
        assert stats["trials_by_registry"] == {"CTIS": 1}
        assert stats["locations_by_class"] == {"NAMED": 4, "MASKED": 1, "COUNTRY_ONLY": 1, "UNPLACEABLE": 1}
        assert stats["distinct_city_keys"] == 6
        assert stats["schema_version"] == 8


# ── Admin CLI ──────────────────────────────────────────────────────────────
def test_storage_cli(tmp_path, capsys):
    db = str(tmp_path / "cli.sqlite3")
    assert storage_cli(["init", "--db", db]) == 0
    out = capsys.readouterr().out
    assert "applied 0001_initial" in out and "applied 0002_run_scope" in out
    assert storage_cli(["init", "--db", db]) == 0
    assert "already up to date" in capsys.readouterr().out
    assert storage_cli(["check", "--db", db]) == 0
    assert "integrity_check : ok" in capsys.readouterr().out
    assert storage_cli(["status", "--db", db]) == 0
    assert '"schema_version": 8' in capsys.readouterr().out


def test_cli_status_on_unmigrated_db_is_clean_error(tmp_path, capsys):
    assert storage_cli(["status", "--db", str(tmp_path / "x.sqlite3")]) == 2
    assert "init" in capsys.readouterr().err


def test_db_path_from_environment(tmp_path, monkeypatch):
    target = tmp_path / "env.sqlite3"
    monkeypatch.setenv("SITE_INTEL_DB", str(target))
    repo = SqliteTrialRepository()
    assert repo.path == Path(target) and target.exists()
    assert isinstance(sqlite3.connect(target), sqlite3.Connection)


def test_watermarks_are_isolated_per_scope(repo):
    run = repo.start_run(Registry.CTGOV, "cond=alzheimer")
    repo.finish_run(run.run_id, status=RunStatus.SUCCEEDED, watermark_after="2026-10-01")
    assert repo.last_watermark(Registry.CTGOV, "cond=alzheimer") == "2026-10-01"
    assert repo.last_watermark(Registry.CTGOV) is None
    assert repo.start_run(Registry.CTGOV, "cond=diabetes").watermark_before is None


def test_existing_v1_database_upgrades_in_place(tmp_path):
    db = tmp_path / "old.sqlite3"
    conn = connect(db)
    migrate(conn, _only_first_migration(tmp_path))
    conn.execute("INSERT INTO ingestion_run (run_id, registry, started_at, status) "
                 "VALUES ('r1', 'CTGOV', 'x', 'SUCCEEDED')")
    conn.close()
    repo = SqliteTrialRepository(db)  # applies 0002–0008
    assert repo.stats()["schema_version"] == 8
    assert repo.recent_runs(1)[0].scope == ""


def _only_first_migration(tmp_path):
    from site_intelligence.storage.database import MIGRATIONS_DIR
    target = tmp_path / "m1"
    target.mkdir()
    (target / "0001_initial.sql").write_text((MIGRATIONS_DIR / "0001_initial.sql").read_text())
    return target

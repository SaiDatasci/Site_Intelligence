"""
SQLite implementation of ``TrialRepository``.

Write path for one trial (single transaction / savepoint):
    1. compare content hash → UNCHANGED trials only refresh ``retrieved_at``
    2. upsert the ``trial`` row (full canonical JSON + query columns)
    3. replace child rows (identifiers, sponsors, conditions, locations,
       country statuses, missing fields) and upsert ``site`` rows
    4. rebuild the trial's ``area_trial`` rows (one per city key)

``trial.record_json`` is the source of truth; every other table is a
projection rebuilt from it, so projections can never drift from the record.
Use a file path, not ":memory:" — each operation opens its own connection.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from ..models.enums import PROTOCOL_STATED_TIERS  # noqa: F401
from ..models.enums import LocationClass, RecruitingNow, Registry, SecondaryIdType
from ..models.trial_record import TrialLocation, TrialRecord
from ..models.values import PartialDate
from .database import (
    MigrationError,
    connect,
    discover_migrations,
    migrate,
    resolve_db_path,
    schema_version,
    schema_version_of,
    transaction,
    utc_now,
)
from .repository import (
    AggregationInputs,
    AreaTrialRow,
    BatchResult,
    ConditionRow,
    CountryStatusRow,
    IngestionRun,
    LinkageResult,
    QualityIssue,
    RawPayload,
    RecruitingSource,
    RunStatus,
    SiteCandidateRow,
    SiteDecisionRow,
    SiteLinkRow,
    SiteRow,
    TrialFactRow,
    TrialRepository,
    UpsertOutcome,
)

_CHILD_TABLES = (
    "trial_investigator",
    "trial_secondary_id",
    "trial_sponsor",
    "trial_condition",
    "trial_location",
    "country_status",
    "trial_missing_field",
    "area_trial",
)
_REGISTRY_OF_ID_TYPE = {SecondaryIdType.NCT: Registry.CTGOV, SecondaryIdType.EU_CT: Registry.CTIS}


def _date(value: PartialDate | None) -> tuple[str | None, str | None]:
    return (None, None) if value is None else (value.value.isoformat(), value.precision.value)


# How a record was acquired is not part of its content: the same trial fetched
# via the API or imported from a saved file must hash identically.
_ACQUISITION_FIELDS = {"retrieved_at", "channel", "source_url", "adapter_version"}


def _content_hash(trial: TrialRecord) -> str:
    payload = trial.model_dump_json(exclude={"provenance": _ACQUISITION_FIELDS})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_STATED_TIER_VALUES = frozenset(t.value for t in PROTOCOL_STATED_TIERS)


class SqliteTrialRepository(TrialRepository):
    def __init__(self, path: str | Path | None = None, *, migrate_on_open: bool = True) -> None:
        self.path = resolve_db_path(path)
        if str(self.path) == ":memory:":
            raise ValueError("SqliteTrialRepository needs a file path (each operation opens a connection)")
        conn = connect(self.path)
        try:
            if migrate_on_open:
                migrate(conn)
            else:
                expected = len(discover_migrations())
                current = schema_version(conn)
                if current != expected:
                    raise MigrationError(
                        f"database schema is at version {current}, code expects {expected}; "
                        "run: python main.py db init"
                    )
        finally:
            conn.close()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.path)
        try:
            yield conn
        finally:
            conn.close()

    # ── raw layer ───────────────────────────────────────────────────────────
    def store_raw(self, raw: RawPayload) -> bool:
        with self._connection() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO raw_record
                   (registry, registry_id, payload_hash, fetched_at, source_url, channel, adapter_version, payload)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    raw.registry.value,
                    raw.registry_id,
                    raw.payload_hash,
                    raw.fetched_at.isoformat(timespec="seconds"),
                    raw.source_url,
                    raw.channel,
                    raw.adapter_version,
                    raw.compressed(),
                ),
            )
            return cur.rowcount == 1

    def iter_latest_raw(self, registry: Registry) -> Iterator[RawPayload]:
        with self._connection() as conn:
            rows = conn.execute(
                """SELECT r.* FROM raw_record r
                   JOIN (SELECT registry_id, MAX(fetched_at) AS latest FROM raw_record
                         WHERE registry = ? GROUP BY registry_id) m
                     ON r.registry_id = m.registry_id AND r.fetched_at = m.latest
                   WHERE r.registry = ? ORDER BY r.registry_id""",
                (registry.value, registry.value),
            ).fetchall()
        seen: set[str] = set()
        for row in rows:  # identical fetched_at timestamps: keep one payload per trial
            if row["registry_id"] in seen:
                continue
            seen.add(row["registry_id"])
            yield RawPayload(
                registry=registry,
                registry_id=row["registry_id"],
                canonical_json=zlib.decompress(row["payload"]),
                payload_hash=row["payload_hash"],
                fetched_at=datetime.fromisoformat(row["fetched_at"]),
                source_url=row["source_url"],
                channel=row["channel"],
                adapter_version=row["adapter_version"],
            )

    def load_raw(self, registry: Registry, registry_id: str) -> Any | None:
        with self._connection() as conn:
            row = conn.execute(
                """SELECT payload FROM raw_record WHERE registry = ? AND registry_id = ?
                   ORDER BY fetched_at DESC, rowid DESC LIMIT 1""",
                (registry.value, registry_id),
            ).fetchone()
        return None if row is None else RawPayload.decompress(row["payload"])

    # ── canonical layer: writes ─────────────────────────────────────────────
    def upsert_trial(self, trial: TrialRecord) -> UpsertOutcome:
        with self._connection() as conn, transaction(conn):
            return self._write_trial(conn, trial)

    def upsert_trials(self, trials: list[TrialRecord]) -> BatchResult:
        result = BatchResult()
        with self._connection() as conn, transaction(conn):
            for trial in trials:
                conn.execute("SAVEPOINT trial_write")
                try:
                    outcome = self._write_trial(conn, trial)
                except Exception as exc:  # isolate the failure; keep the rest of the batch
                    conn.execute("ROLLBACK TO trial_write")
                    conn.execute("RELEASE trial_write")
                    result.failed.append((trial.trial_uid, f"{type(exc).__name__}: {exc}"))
                    continue
                conn.execute("RELEASE trial_write")
                result.add(outcome, trial.trial_uid)
        return result

    def _write_trial(self, conn: sqlite3.Connection, trial: TrialRecord) -> UpsertOutcome:
        uid = trial.trial_uid
        content_hash = _content_hash(trial)
        record_json = trial.model_dump_json()
        retrieved_at = trial.provenance.retrieved_at.isoformat(timespec="seconds")
        now = utc_now()

        existing = conn.execute("SELECT content_hash FROM trial WHERE trial_uid = ?", (uid,)).fetchone()
        if existing is not None and existing["content_hash"] == content_hash:
            prov = trial.provenance
            conn.execute(
                """UPDATE trial SET retrieved_at = ?, record_json = ?, channel = ?, source_url = ?,
                                    adapter_version = ?
                   WHERE trial_uid = ?""",
                (retrieved_at, record_json, prov.channel, prov.source_url, prov.adapter_version, uid),
            )
            return UpsertOutcome.UNCHANGED

        self._upsert_trial_row(conn, trial, content_hash, record_json, retrieved_at, now)
        for table in _CHILD_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE trial_uid = ?", (uid,))  # noqa: S608 (constant names)
        self._insert_children(conn, trial, now)
        self._insert_area_rows(conn, trial)
        return UpsertOutcome.NEW if existing is None else UpsertOutcome.UPDATED

    def _upsert_trial_row(
        self,
        conn: sqlite3.Connection,
        trial: TrialRecord,
        content_hash: str,
        record_json: str,
        retrieved_at: str,
        now: str,
    ) -> None:
        prov = trial.provenance
        lead = trial.lead_sponsor
        start, start_p = _date(trial.start_date)
        pcd, pcd_p = _date(trial.primary_completion_date)
        cd, cd_p = _date(trial.completion_date)
        values: dict[str, Any] = {
            "trial_uid": trial.trial_uid,
            "registry": prov.registry.value,
            "registry_id": prov.registry_id,
            "canonical_trial_id": trial.canonical_trial_id,
            "title": trial.title,
            "recruiting_now": trial.status.recruiting_now.value,
            "lifecycle": trial.status.lifecycle.value,
            "end_reason": trial.status.end_reason.value,
            "status_raw": trial.status.raw,
            "phases": json.dumps([p.value for p in trial.phases]),
            "termination_category": trial.termination.category.value if trial.termination else None,
            "termination_reason_raw": trial.termination.reason_raw if trial.termination else None,
            "is_transition_trial": None if trial.is_transition_trial is None else int(trial.is_transition_trial),
            "start_date": start,
            "start_precision": start_p,
            "primary_completion_date": pcd,
            "primary_completion_precision": pcd_p,
            "completion_date": cd,
            "completion_precision": cd_p,
            "enrollment_count": trial.enrollment.count,
            "enrollment_type": trial.enrollment.enrollment_type.value,
            "completed_participants_count": trial.enrollment.completed_participants,
            "completed_period_count": trial.enrollment.completed_period_count,
            "lead_sponsor_name": lead.name if lead else None,
            "lead_sponsor_key": lead.match_key if lead else None,
            "lead_sponsor_class": lead.sponsor_class.value if lead else None,
            "therapeutic_area_branches": json.dumps(trial.therapeutic_area_branches),
            "channel": prov.channel,
            "source_url": prov.source_url,
            "retrieved_at": retrieved_at,
            "registry_last_updated": prov.registry_last_updated.isoformat() if prov.registry_last_updated else None,
            "adapter_version": prov.adapter_version,
            "normalizer_version": trial.normalizer_version,
            "raw_payload_hash": prov.raw_payload_hash,
            "content_hash": content_hash,
            "record_json": record_json,
            "first_seen_at": now,
            "updated_at": now,
        }
        columns = list(values)
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c not in ("trial_uid", "first_seen_at"))
        conn.execute(
            f"INSERT INTO trial ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "  # noqa: S608
            f"ON CONFLICT (trial_uid) DO UPDATE SET {updates}",
            tuple(values.values()),
        )

    def _insert_children(self, conn: sqlite3.Connection, trial: TrialRecord, now: str) -> None:
        uid = trial.trial_uid
        conn.executemany(
            "INSERT INTO trial_secondary_id (trial_uid, id_type, id_value) VALUES (?, ?, ?)",
            [(uid, s.id_type.value, s.value) for s in trial.secondary_ids],
        )
        conn.executemany(
            """INSERT INTO trial_sponsor (trial_uid, ordinal, name, match_key, sponsor_class, class_source, is_lead)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (uid, i, s.name, s.match_key, s.sponsor_class.value, s.class_source.value, int(s.is_lead))
                for i, s in enumerate(trial.sponsors)
            ],
        )
        conn.executemany(
            """INSERT INTO trial_condition (trial_uid, ordinal, raw_text, match_tier, mesh_ui, mesh_label, tree_numbers)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (uid, i, c.raw_text, c.match_tier.value, c.mesh_ui, c.mesh_label, json.dumps(c.mesh_tree_numbers))
                for i, c in enumerate(trial.conditions)
            ],
        )
        conn.executemany(  # no contact columns: personal data stays out of queryable tables
            """INSERT INTO trial_investigator (trial_uid, ordinal, name, name_key, role, affiliation,
                                               location_ordinal, site_id, orcid)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [(uid, i.ordinal, i.name, i.name_key, i.role.value, i.affiliation, i.location_ordinal, i.site_id,
              i.orcid) for i in trial.investigators],
        )
        conn.executemany(
            "INSERT INTO trial_missing_field (trial_uid, field, reason, detail) VALUES (?, ?, ?, ?)",
            [(uid, m.field, m.reason.value, m.detail) for m in trial.missing_fields],
        )

        for loc in trial.named_locations:
            conn.execute(
                """INSERT INTO site (site_id, display_name, city_normalized, country_iso, city_key,
                                       name_key, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (site_id) DO UPDATE
                   SET name_key = excluded.name_key, updated_at = excluded.updated_at""",
                (
                    loc.site_id,
                    loc.facility_raw or loc.facility_normalized,
                    loc.city_normalized,
                    loc.country_iso,
                    loc.city_key,
                    loc.facility_key,
                    now,
                    now,
                ),
            )
        conn.executemany(
            """INSERT INTO trial_location (
                   location_uid, trial_uid, ordinal, location_class, masking_reason, facility_raw,
                   facility_normalized, department, address_line, postcode, city_raw, city_normalized,
                   country_raw, country_iso, city_key, recruiting_now, lifecycle, status_raw,
                   lat, lon, geo_precision, geo_source, site_id, sponsor_label_mismatch)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [self._location_row(uid, loc) for loc in trial.locations],
        )

        columns = (
            "trial_uid", "country_iso", "recruiting_now", "lifecycle", "end_reason", "status_raw",
            "planned_participants", "site_count",
            "decision_date", "decision_precision", "trial_start", "trial_start_precision",
            "recruitment_start", "recruitment_start_precision", "recruitment_end", "recruitment_end_precision",
            "trial_end", "trial_end_precision", "early_termination", "early_termination_precision",
            "termination_category", "termination_reason_raw",
        )
        rows = []
        for cs in trial.country_statuses:
            dates = [
                v
                for d in (cs.decision_date, cs.trial_start, cs.recruitment_start,
                          cs.recruitment_end, cs.trial_end, cs.early_termination)
                for v in _date(d)
            ]
            rows.append(
                (uid, cs.country_iso, cs.status.recruiting_now.value, cs.status.lifecycle.value,
                 cs.status.end_reason.value, cs.status.raw, cs.planned_participants, cs.site_count, *dates,
                 cs.termination.category.value if cs.termination else None,
                 cs.termination.reason_raw if cs.termination else None)
            )
        conn.executemany(
            f"INSERT INTO country_status ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",  # noqa: S608
            rows,
        )

    @staticmethod
    def _location_row(uid: str, loc: TrialLocation) -> tuple[Any, ...]:
        geo = loc.geo
        return (
            loc.location_uid(uid), uid, loc.ordinal, loc.location_class.value, loc.masking_reason.value,
            loc.facility_raw, loc.facility_normalized, loc.department, loc.address_line, loc.postcode,
            loc.city_raw, loc.city_normalized, loc.country_raw, loc.country_iso, loc.city_key,
            loc.status.recruiting_now.value if loc.status else None,
            loc.status.lifecycle.value if loc.status else None,
            loc.status.raw if loc.status else None,
            geo.lat if geo else None, geo.lon if geo else None,
            geo.precision.value if geo else None, geo.source.value if geo else None,
            loc.site_id, int(loc.sponsor_label_mismatch),
        )

    def _insert_area_rows(self, conn: sqlite3.Connection, trial: TrialRecord) -> None:
        by_city: dict[str, list[TrialLocation]] = defaultdict(list)
        for loc in trial.locations:
            if (key := loc.city_key) is not None:
                by_city[key].append(loc)
        if not by_city:
            return

        country_status = {cs.country_iso: cs for cs in trial.country_statuses}
        lead = trial.lead_sponsor
        start, start_p = _date(trial.start_date)
        phases = json.dumps([p.value for p in trial.phases])
        rows = []
        for city_key, locs in by_city.items():
            classes = Counter(loc.location_class for loc in locs)
            iso = locs[0].country_iso
            recruiting, source, lifecycle = self._area_recruiting(trial, locs, country_status.get(iso))
            rows.append(
                (city_key, trial.trial_uid, iso,
                 classes[LocationClass.NAMED], classes[LocationClass.MASKED], classes[LocationClass.COUNTRY_ONLY],
                 recruiting, source, lifecycle, phases, start, start_p,
                 lead.match_key if lead else None, lead.name if lead else None,
                 lead.sponsor_class.value if lead else None)
            )
        conn.executemany(f"INSERT INTO area_trial VALUES ({', '.join('?' * 15)})", rows)  # noqa: S608

    @staticmethod
    def _area_recruiting(trial: TrialRecord, locs: list[TrialLocation], country) -> tuple[str, str, str]:
        """Most specific evidence wins: location status → country status → trial status."""
        statuses = [loc.status.recruiting_now for loc in locs if loc.status is not None]
        if RecruitingNow.YES in statuses:
            return RecruitingNow.YES.value, RecruitingSource.LOCATION.value, "ONGOING"
        if statuses and len(statuses) == len(locs) and all(s is RecruitingNow.NO for s in statuses):
            return RecruitingNow.NO.value, RecruitingSource.LOCATION.value, trial.status.lifecycle.value
        if country is not None and country.status.recruiting_now is not RecruitingNow.UNKNOWN:
            return country.status.recruiting_now.value, RecruitingSource.COUNTRY.value, country.status.lifecycle.value
        return trial.status.recruiting_now.value, RecruitingSource.TRIAL.value, trial.status.lifecycle.value

    # ── canonical layer: reads ──────────────────────────────────────────────
    def get_trial(self, trial_uid: str) -> TrialRecord | None:
        with self._connection() as conn:
            row = conn.execute("SELECT record_json, canonical_trial_id FROM trial WHERE trial_uid = ?",
                               (trial_uid,)).fetchone()
        if row is None:
            return None
        trial = TrialRecord.model_validate_json(row["record_json"])
        # the canonical ID is a linkage result, not registry content: the column is authoritative
        return trial.model_copy(update={"canonical_trial_id": row["canonical_trial_id"]})

    # ── cross-registry linkage ──────────────────────────────────────────────
    _LINK_TYPES = (SecondaryIdType.NCT.value, SecondaryIdType.EU_CT.value, SecondaryIdType.EUDRACT.value)

    def assign_canonical_ids(self) -> LinkageResult:
        """
        Union-find over identifier links. Strong links (a trial cites another
        registry's own ID) are applied before shared-EudraCT links. A link is
        refused if it would put two trials of the same registry in one group
        (e.g. a parent study and its extension sharing a EudraCT number).
        The canonical ID of a group is its smallest trial UID (stable, deterministic).
        """
        with self._connection() as conn:
            trials = {r["trial_uid"]: (r["registry"], r["registry_id"], r["canonical_trial_id"])
                      for r in conn.execute("SELECT trial_uid, registry, registry_id, canonical_trial_id FROM trial")}
            links = conn.execute(
                f"SELECT trial_uid, id_type, id_value FROM trial_secondary_id "  # noqa: S608
                f"WHERE id_type IN ({', '.join('?' * len(self._LINK_TYPES))})", self._LINK_TYPES).fetchall()

            parent = {uid: uid for uid in trials}
            registries = {uid: {reg} for uid, (reg, _, _) in trials.items()}

            def find(uid: str) -> str:
                while parent[uid] != uid:
                    parent[uid] = parent[parent[uid]]
                    uid = parent[uid]
                return uid

            result = LinkageResult(trials=len(trials))

            def union(a: str, b: str, via: str) -> None:
                ra, rb = find(a), find(b)
                if ra == rb:
                    return
                if registries[ra] & registries[rb]:
                    result.conflicts.append(f"{a} ↔ {b} via {via}")
                    return
                parent[rb] = ra
                registries[ra] |= registries.pop(rb)

            owner = {("NCT", rid): uid for uid, (reg, rid, _) in trials.items() if reg == Registry.CTGOV.value}
            owner |= {("EU_CT", rid): uid for uid, (reg, rid, _) in trials.items() if reg == Registry.CTIS.value}
            eudract: dict[str, list[str]] = defaultdict(list)
            for link in links:
                if link["id_type"] == SecondaryIdType.EUDRACT.value:
                    eudract[link["id_value"]].append(link["trial_uid"])
                elif (target := owner.get((link["id_type"], link["id_value"]))) is not None:
                    union(link["trial_uid"], target, f"{link['id_type']} {link['id_value']}")
            for value, uids in eudract.items():
                for other in uids[1:]:
                    union(uids[0], other, f"EudraCT {value}")

            groups: dict[str, list[str]] = defaultdict(list)
            for uid in trials:
                groups[find(uid)].append(uid)
            updates = []
            for members in groups.values():
                canonical = min(members)
                updates += [(canonical, uid) for uid in members if trials[uid][2] != canonical]
            with transaction(conn):
                conn.executemany("UPDATE trial SET canonical_trial_id = ? WHERE trial_uid = ?", updates)

        result.groups = len(groups)
        result.multi_registry_groups = sum(1 for m in groups.values() if len(m) > 1)
        result.changed = len(updates)
        return result

    # ── site entity resolution ──────────────────────────────────────────────
    def site_rows(self, site_ids: Sequence[str] | None = None) -> list[SiteRow]:
        sql = """SELECT s.site_id, s.city_key, s.country_iso,
                        COALESCE(s.name_key, lower(s.display_name)) AS name_key, s.display_name,
                        COUNT(l.location_uid) AS links, s.canonical_site_id, s.resolution
                 FROM site s LEFT JOIN trial_location l ON l.site_id = s.site_id"""
        params: tuple = ()
        if site_ids:
            sql += f" WHERE s.site_id IN ({', '.join('?' * len(site_ids))})"
            params = tuple(site_ids)
        with self._connection() as conn:
            return [SiteRow(**dict(r)) for r in conn.execute(sql + " GROUP BY s.site_id", params)]

    def site_group(self, canonical_site_id: str) -> list[SiteRow]:
        with self._connection() as conn:
            rows = conn.execute(
                """SELECT s.site_id, s.city_key, s.country_iso,
                          COALESCE(s.name_key, lower(s.display_name)) AS name_key, s.display_name,
                          COUNT(l.location_uid) AS links, s.canonical_site_id, s.resolution
                   FROM site s LEFT JOIN trial_location l ON l.site_id = s.site_id
                   WHERE COALESCE(s.canonical_site_id, s.site_id) = ? GROUP BY s.site_id""",
                (canonical_site_id,)).fetchall()
        return [SiteRow(**dict(r)) for r in rows]

    def trials_at_sites(self, site_ids: Sequence[str]) -> list[str]:
        ids = list(dict.fromkeys(site_ids))
        if not ids:
            return []
        with self._connection() as conn:
            rows = conn.execute(
                f"""SELECT COALESCE(t.canonical_trial_id, t.trial_uid) AS cid, MAX(COALESCE(t.start_date, '')) AS s
                    FROM trial_location l JOIN trial t ON t.trial_uid = l.trial_uid
                    WHERE l.site_id IN ({', '.join('?' * len(ids))})
                    GROUP BY cid ORDER BY s DESC, cid""", ids)  # noqa: S608
            return [r["cid"] for r in rows]

    def site_decisions(self) -> dict[tuple[str, str, str], str]:
        with self._connection() as conn:
            return {(r["city_key"], r["key_a"], r["key_b"]): r["decision"]
                    for r in conn.execute("SELECT city_key, key_a, key_b, decision FROM site_merge_decision")}

    def save_site_resolution(
        self, canonical: dict[str, str], resolution: dict[str, str], candidates: list[SiteCandidateRow]
    ) -> None:
        with self._connection() as conn, transaction(conn):
            conn.executemany("UPDATE site SET canonical_site_id = ?, resolution = ? WHERE site_id = ?",
                             [(canonical[sid], resolution[sid], sid) for sid in canonical])
            conn.execute("DELETE FROM site_merge_candidate")
            conn.executemany(
                "INSERT OR IGNORE INTO site_merge_candidate VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(c.city_key, c.site_a, c.site_b, c.key_a, c.key_b, c.shared, c.reason) for c in candidates])

    def site_decision_rows(self) -> list[SiteDecisionRow]:
        with self._connection() as conn:
            return [SiteDecisionRow(**dict(r)) for r in conn.execute(
                "SELECT city_key, key_a, key_b, decision, name_a, name_b FROM site_merge_decision")]

    def record_site_decision(self, city_key: str, key_a: str, key_b: str, decision: str,
                             note: str | None = None, name_a: str | None = None,
                             name_b: str | None = None) -> None:
        if decision not in ("APPROVE", "REJECT"):
            raise ValueError("decision must be APPROVE or REJECT")
        (a, na), (b, nb) = sorted(((key_a, name_a), (key_b, name_b)), key=lambda kv: kv[0])
        with self._connection() as conn:
            conn.execute(
                """INSERT INTO site_merge_decision (city_key, key_a, key_b, decision, decided_at, note, name_a, name_b)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (city_key, key_a, key_b) DO UPDATE
                   SET decision = excluded.decision, decided_at = excluded.decided_at, note = excluded.note,
                       name_a = COALESCE(excluded.name_a, name_a), name_b = COALESCE(excluded.name_b, name_b)""",
                (city_key, a, b, decision, utc_now(), note, na, nb))

    def site_candidates(self, *, city_key: str | None = None, country_iso: str | None = None
                        ) -> list[SiteCandidateRow]:
        sql, params = "SELECT * FROM site_merge_candidate WHERE 1 = 1", []
        if city_key:
            sql, params = sql + " AND city_key = ?", [*params, city_key]
        if country_iso:
            sql, params = sql + " AND substr(city_key, 1, 2) = ?", [*params, country_iso.upper()]
        with self._connection() as conn:
            return [SiteCandidateRow(**dict(r)) for r in conn.execute(sql + " ORDER BY city_key, site_a", params)]

    def prune_orphan_sites(self) -> int:
        with self._connection() as conn, transaction(conn):
            cur = conn.execute(
                "DELETE FROM site WHERE site_id NOT IN "
                "(SELECT DISTINCT site_id FROM trial_location WHERE site_id IS NOT NULL)")
            return cur.rowcount

    def canonical_group(self, trial_uid: str) -> list[str]:
        with self._connection() as conn:
            return [r["trial_uid"] for r in conn.execute(
                """SELECT trial_uid FROM trial WHERE canonical_trial_id =
                       (SELECT canonical_trial_id FROM trial WHERE trial_uid = ?) ORDER BY trial_uid""",
                (trial_uid,))]

    def get_trials(self, trial_uids: Sequence[str]) -> dict[str, TrialRecord]:
        uids = list(dict.fromkeys(trial_uids))
        out: dict[str, TrialRecord] = {}
        with self._connection() as conn:
            for start in range(0, len(uids), 500):  # stay well under SQLite's parameter limit
                chunk = uids[start:start + 500]
                rows = conn.execute(
                    f"SELECT trial_uid, record_json, canonical_trial_id FROM trial "  # noqa: S608
                    f"WHERE trial_uid IN ({', '.join('?' * len(chunk))})", chunk)
                for row in rows:
                    trial = TrialRecord.model_validate_json(row["record_json"])
                    out[row["trial_uid"]] = trial.model_copy(update={"canonical_trial_id": row["canonical_trial_id"]})
        return out

    def canonical_trial_count(self) -> int:
        with self._connection() as conn:
            return conn.execute("SELECT COUNT(DISTINCT COALESCE(canonical_trial_id, trial_uid)) FROM trial"
                                ).fetchone()[0]

    def data_version(self) -> str:
        with self._connection() as conn:
            runs = conn.execute("SELECT COUNT(*), COALESCE(MAX(finished_at), '') FROM ingestion_run "
                                "WHERE status != 'RUNNING'").fetchone()
            decisions = conn.execute("SELECT COUNT(*), COALESCE(MAX(decided_at), '') FROM site_merge_decision"
                                     ).fetchone()
        raw = f"{runs[0]}|{runs[1]}|{decisions[0]}|{decisions[1]}|{schema_version_of(self.path)}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    # ── prevalence layer (migration 0008) ────────────────────────────────────
    def upsert_prevalence_source(self, source) -> None:
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO prevalence_source (source_id, source_name, release_vintage, licence, "
                "source_url, retrieved_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (source_id) DO UPDATE SET source_name = excluded.source_name, "
                "release_vintage = excluded.release_vintage, licence = excluded.licence, "
                "source_url = excluded.source_url, retrieved_at = excluded.retrieved_at",
                (source.source_id, source.source_name, source.release_vintage, source.licence,
                 source.source_url, source.retrieved_at.isoformat()))

    def prevalence_sources(self) -> list:
        from ..epidemiology.models import PrevalenceSource
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM prevalence_source ORDER BY source_id").fetchall()
        return [PrevalenceSource(**dict(r)) for r in rows]

    def upsert_cause_mappings(self, mappings: list) -> int:
        with self._connection() as conn:
            conn.executemany(
                "INSERT INTO mesh_cause_map (mesh_ui, source_id, cause_code, icd11_code, match_tier, "
                "decided_by, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (mesh_ui, source_id) DO UPDATE SET cause_code = excluded.cause_code, "
                "icd11_code = excluded.icd11_code, match_tier = excluded.match_tier, "
                "decided_by = excluded.decided_by, decided_at = excluded.decided_at",
                [(m.mesh_ui, m.source_id, m.cause_code, m.icd11_code, m.match_tier, m.decided_by,
                  m.decided_at.isoformat() if m.decided_at else None) for m in mappings])
        return len(mappings)

    def cause_mappings(self, mesh_ui: str) -> list:
        from ..epidemiology.models import CauseMapping
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM mesh_cause_map WHERE mesh_ui = ? ORDER BY source_id",
                                (mesh_ui,)).fetchall()
        return [CauseMapping(**dict(r)) for r in rows]

    def upsert_prevalence_estimates(self, estimates: list) -> int:
        with self._connection() as conn:
            conn.executemany(
                "INSERT INTO prevalence_estimate (source_id, mesh_ui, country_iso, year, sex, age_group, "
                "metric, prevalence_pct, value, lower_bound, upper_bound) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (source_id, mesh_ui, country_iso, year, sex, age_group, metric) DO UPDATE SET "
                "prevalence_pct = excluded.prevalence_pct, value = excluded.value, "
                "lower_bound = excluded.lower_bound, upper_bound = excluded.upper_bound",
                [(e.source_id, e.mesh_ui, e.country_iso, e.year, e.sex, e.age_group, e.metric,
                  e.prevalence_pct, e.value, e.lower_bound, e.upper_bound) for e in estimates])
        return len(estimates)

    def prevalence_estimates(self, *, mesh_ui: str, source_id: str,
                             countries: list | tuple = (), year: int | None = None) -> list:
        """Latest year per (country, stratum) unless an explicit year is given."""
        from ..epidemiology.models import PrevalenceEstimate
        sql = ["SELECT * FROM prevalence_estimate WHERE mesh_ui = ? AND source_id = ?"]
        args: list = [mesh_ui, source_id]
        if countries:
            sql.append(f"AND country_iso IN ({','.join('?' * len(countries))})")
            args.extend(countries)
        if year is not None:
            sql.append("AND year = ?")
            args.append(year)
        else:
            sql.append("AND year = (SELECT MAX(year) FROM prevalence_estimate p2 "
                       "WHERE p2.mesh_ui = prevalence_estimate.mesh_ui "
                       "AND p2.source_id = prevalence_estimate.source_id "
                       "AND p2.country_iso = prevalence_estimate.country_iso)")
        sql.append("ORDER BY country_iso, metric")
        with self._connection() as conn:
            rows = conn.execute(" ".join(sql), args).fetchall()
        return [PrevalenceEstimate(**dict(r)) for r in rows]

    def site_coordinates(self, site_ids: Sequence[str]) -> dict[str, tuple[float, float]]:
        ids = list(dict.fromkeys(site_ids))
        out: dict[str, tuple[float, float]] = {}
        with self._connection() as conn:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ", ".join("?" * len(chunk))
                rows = conn.execute(
                    f"""SELECT COALESCE(s.canonical_site_id, s.site_id) AS site, AVG(l.lat) AS lat, AVG(l.lon) AS lon
                        FROM trial_location l JOIN site s ON s.site_id = l.site_id
                        WHERE l.lat IS NOT NULL AND COALESCE(s.canonical_site_id, s.site_id) IN ({marks})
                        GROUP BY site""", chunk)  # noqa: S608
                out.update({r["site"]: (r["lat"], r["lon"]) for r in rows})
        return out

    def city_coordinates(self, city_keys: Sequence[str]) -> dict[str, tuple[float, float]]:
        keys = list(dict.fromkeys(city_keys))
        out: dict[str, tuple[float, float]] = {}
        with self._connection() as conn:
            for start in range(0, len(keys), 500):
                chunk = keys[start:start + 500]
                rows = conn.execute(
                    f"""SELECT city_key, AVG(lat) AS lat, AVG(lon) AS lon FROM trial_location
                        WHERE lat IS NOT NULL AND city_key IN ({', '.join('?' * len(chunk))})
                        GROUP BY city_key""", chunk)  # noqa: S608
                out.update({r["city_key"]: (r["lat"], r["lon"]) for r in rows})
        return out

    def condition_trial_counts(self, mesh_uis: Sequence[str]) -> dict[str, int]:
        uis = list(dict.fromkeys(mesh_uis))
        if not uis:
            return {}
        with self._connection() as conn:
            rows = conn.execute(
                f"""SELECT tc.mesh_ui, COUNT(DISTINCT COALESCE(t.canonical_trial_id, t.trial_uid))
                    FROM trial_condition tc JOIN trial t ON t.trial_uid = tc.trial_uid
                    WHERE tc.mesh_ui IN ({', '.join('?' * len(uis))}) GROUP BY tc.mesh_ui""", uis)  # noqa: S608
            return {r[0]: r[1] for r in rows}

    def tagged_descriptor_uis(self) -> list[str]:
        """
        Descriptors that actually tag at least one trial.

        Only these can contribute to a subtree count, and there are far fewer of them than
        the MeSH index holds, so expanding a subtree against this set instead of the whole
        vocabulary is what keeps the typeahead interactive.
        """
        with self._connection() as conn:
            return [r[0] for r in conn.execute(
                "SELECT DISTINCT mesh_ui FROM trial_condition WHERE mesh_ui IS NOT NULL AND mesh_ui <> ''")]

    def condition_trial_counts_for_groups(self, groups: dict[str, list[str]]) -> dict[str, int]:
        """
        Distinct canonical trials per GROUP of descriptors, under the indication rule.

        Two corrections over a plain tag count, both matching what the ranker now does, so
        the typeahead cannot advertise a number the leaderboard will not reproduce:

        * **Subtree, not just the descriptor.** ``condition_trial_counts`` counts a
          descriptor's own tag only, while a query expands to its tree numbers. D003920
          Diabetes Mellitus is tagged on 22 trials but 49 match it once descendants count.
        * **Stated conditions win.** A trial that names its own conditions is counted only
          where one of THOSE matches; the registry's derived browse list is used only for
          trials that state nothing. Without this a solid-tumour study counts toward
          diabetes because the derived list mentions it.

        A trial tagged with both a parent and its child is counted once, which is why this
        unions canonical trial ids per group rather than summing per descriptor.
        """
        every = sorted({ui for uis in groups.values() for ui in uis})
        if not every:
            return {key: 0 for key in groups}
        placeholders = ', '.join('?' * len(every))
        with self._connection() as conn:
            rows = conn.execute(
                f"""SELECT tc.mesh_ui, tc.match_tier,
                           COALESCE(t.canonical_trial_id, t.trial_uid) AS canonical,
                           tc.trial_uid
                    FROM trial_condition tc JOIN trial t ON t.trial_uid = tc.trial_uid
                    WHERE tc.mesh_ui IN ({placeholders})""", every).fetchall()  # noqa: S608
            # Trials that state at least one condition of their own, anywhere in their rows
            # — not only among the descriptors in `every`, or a trial whose stated condition
            # lies outside this query would look unstated and fall back to derived tags.
            stated_trials = {
                r[0] for r in conn.execute(
                    f"""SELECT DISTINCT trial_uid FROM trial_condition
                        WHERE mesh_ui IS NOT NULL AND match_tier IN ({
                            ', '.join('?' * len(PROTOCOL_STATED_TIERS))})""",
                    [t.value for t in PROTOCOL_STATED_TIERS])
            }
        by_ui: dict[str, set[str]] = {}
        for mesh_ui, match_tier, canonical, trial_uid in rows:
            if trial_uid in stated_trials and match_tier not in _STATED_TIER_VALUES:
                continue                      # this trial speaks for itself; ignore derived
            by_ui.setdefault(mesh_ui, set()).add(canonical)
        return {key: len(set().union(*(by_ui.get(ui, set()) for ui in uis)) if uis else set())
                for key, uis in groups.items()}

    def trial_uids_for_identifier(self, id_type: SecondaryIdType, value: str) -> list[str]:
        value = value.strip().upper()
        sql = "SELECT trial_uid FROM trial_secondary_id WHERE id_type = ? AND id_value = ?"
        params: list[Any] = [id_type.value, value]
        registry = _REGISTRY_OF_ID_TYPE.get(id_type)
        if registry is not None:
            sql += " UNION SELECT trial_uid FROM trial WHERE registry = ? AND registry_id = ?"
            params += [registry.value, value]
        with self._connection() as conn:
            return sorted(r["trial_uid"] for r in conn.execute(sql, params))

    # ── area layer ──────────────────────────────────────────────────────────
    def area_trials(self, *, country_iso: str | None = None, city_key: str | None = None) -> list[AreaTrialRow]:
        clauses, params = [], []
        if country_iso is not None:
            clauses.append("country_iso = ?")
            params.append(country_iso.upper())
        if city_key is not None:
            clauses.append("city_key = ?")
            params.append(city_key)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connection() as conn:
            rows = conn.execute(f"SELECT * FROM area_trial {where} ORDER BY city_key, trial_uid", params).fetchall()  # noqa: S608
        return [
            AreaTrialRow(**{**dict(r), "phases": tuple(json.loads(r["phases"]))})
            for r in rows
        ]

    def aggregation_inputs(self, countries: Sequence[str] | None = None) -> AggregationInputs:
        isos = sorted({c.strip().upper() for c in countries}) if countries else []
        if isos:
            marks = ", ".join("?" * len(isos))
            scope = f"SELECT DISTINCT trial_uid FROM area_trial WHERE country_iso IN ({marks})"  # noqa: S608
            params: tuple = tuple(isos)
        else:
            scope, params = "SELECT trial_uid FROM trial", ()
        country_filter = f" AND {{col}} IN ({', '.join('?' * len(isos))})" if isos else ""

        with self._connection() as conn:
            trials = [
                TrialFactRow(**{**dict(r), "phases": tuple(json.loads(r["phases"])),
                                "therapeutic_area_branches": tuple(json.loads(r["therapeutic_area_branches"]))})
                for r in conn.execute(
                    f"""SELECT trial_uid, canonical_trial_id, registry, recruiting_now, lifecycle, end_reason,
                               phases, termination_category, start_date, start_precision,
                               primary_completion_date, primary_completion_precision,
                               completion_date, completion_precision, lead_sponsor_key, lead_sponsor_name,
                               lead_sponsor_class, registry_last_updated, therapeutic_area_branches
                        FROM trial WHERE trial_uid IN ({scope})""", params)  # noqa: S608
            ]
            conditions = [
                ConditionRow(r["trial_uid"], r["mesh_ui"], r["match_tier"], tuple(json.loads(r["tree_numbers"])))
                for r in conn.execute(
                    f"SELECT trial_uid, mesh_ui, match_tier, tree_numbers FROM trial_condition "  # noqa: S608
                    f"WHERE trial_uid IN ({scope})", params)
            ]
            site_links = [
                SiteLinkRow(**dict(r))
                for r in conn.execute(
                    f"""SELECT COALESCE(s.canonical_site_id, s.site_id) AS site_id,
                               COALESCE(c.display_name, s.display_name) AS display_name,
                               s.city_key, s.country_iso, l.trial_uid,
                               l.recruiting_now AS location_recruiting, s.site_id AS variant_site_id
                        FROM trial_location l
                        JOIN site s ON s.site_id = l.site_id
                        LEFT JOIN site c ON c.site_id = s.canonical_site_id
                        WHERE l.location_class = 'NAMED'{country_filter.format(col="s.country_iso")}""",  # noqa: S608
                    params)
            ]
            country_statuses = [
                CountryStatusRow(**dict(r))
                for r in conn.execute(
                    f"""SELECT trial_uid, country_iso, recruiting_now, end_reason, termination_category
                        FROM country_status WHERE 1 = 1{country_filter.format(col="country_iso")}""",  # noqa: S608
                    params)
            ]
            areas = [
                AreaTrialRow(**{**dict(r), "phases": tuple(json.loads(r["phases"]))})
                for r in conn.execute(
                    f"SELECT * FROM area_trial WHERE 1 = 1{country_filter.format(col='country_iso')}",  # noqa: S608
                    params)
            ]
        return AggregationInputs(trials=trials, conditions=conditions, site_links=site_links,
                                 country_statuses=country_statuses, areas=areas)

    # ── operations ──────────────────────────────────────────────────────────
    def start_run(self, registry: Registry, scope: str = "") -> IngestionRun:
        run_id = uuid.uuid4().hex
        watermark = self.last_watermark(registry, scope)
        with self._connection() as conn:
            conn.execute(
                """INSERT INTO ingestion_run (run_id, registry, scope, started_at, status, watermark_before)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (run_id, registry.value, scope, utc_now(), RunStatus.RUNNING.value, watermark),
            )
        return self._get_run(run_id)

    def finish_run(
        self,
        run_id: str,
        *,
        status: RunStatus,
        watermark_after: str | None = None,
        fetched: int = 0,
        batch: BatchResult | None = None,
        error_summary: str | None = None,
    ) -> IngestionRun:
        if status is RunStatus.RUNNING:
            raise ValueError("finish_run needs a final status")
        batch = batch or BatchResult()
        with self._connection() as conn:
            cur = conn.execute(
                """UPDATE ingestion_run
                   SET status = ?, finished_at = ?, watermark_after = ?, records_fetched = ?,
                       records_new = ?, records_updated = ?, records_unchanged = ?, records_failed = ?,
                       error_summary = ?
                   WHERE run_id = ? AND status = 'RUNNING'""",
                (status.value, utc_now(), watermark_after if status is RunStatus.SUCCEEDED else None,
                 fetched, batch.new, batch.updated, batch.unchanged, len(batch.failed), error_summary, run_id),
            )
            if cur.rowcount != 1:
                raise ValueError(f"run {run_id} does not exist or is already finished")
        return self._get_run(run_id)

    def _get_run(self, run_id: str) -> IngestionRun:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM ingestion_run WHERE run_id = ?", (run_id,)).fetchone()
        return IngestionRun(**dict(row))

    def recent_runs(self, limit: int = 10) -> list[IngestionRun]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM ingestion_run ORDER BY started_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [IngestionRun(**dict(r)) for r in rows]

    def last_watermark(self, registry: Registry, scope: str = "") -> str | None:
        with self._connection() as conn:
            row = conn.execute(
                """SELECT watermark_after FROM ingestion_run
                   WHERE registry = ? AND scope = ? AND status = 'SUCCEEDED' AND watermark_after IS NOT NULL
                   ORDER BY finished_at DESC, rowid DESC LIMIT 1""",
                (registry.value, scope),
            ).fetchone()
        return None if row is None else row["watermark_after"]

    def record_issue(self, issue: QualityIssue, run_id: str | None = None) -> None:
        self.record_issues([issue], run_id)

    def record_issues(self, issues: list[QualityIssue], run_id: str | None = None) -> None:
        if not issues:
            return
        now = utc_now()
        with self._connection() as conn, transaction(conn):
            conn.executemany(
                """INSERT INTO data_quality_issue
                   (run_id, registry, registry_id, trial_uid, issue_type, field, detail, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [(run_id, i.registry.value, i.registry_id, i.trial_uid, i.issue_type, i.field,
                  (i.detail or "")[:1000] or None, now) for i in issues],
            )

    def known_issue_details(self, issue_type: str) -> set[str]:
        with self._connection() as conn:
            return {r[0] for r in conn.execute(
                "SELECT DISTINCT detail FROM data_quality_issue WHERE issue_type = ? AND detail IS NOT NULL",
                (issue_type,))}

    def issue_counts(self, run_id: str | None = None) -> dict[str, int]:
        sql = "SELECT issue_type, COUNT(*) FROM data_quality_issue"
        params: tuple = ()
        if run_id is not None:
            sql, params = sql + " WHERE run_id = ?", (run_id,)
        with self._connection() as conn:
            return dict(conn.execute(sql + " GROUP BY issue_type ORDER BY 2 DESC", params).fetchall())

    def stats(self) -> dict[str, Any]:
        tables = ("raw_record", "trial", "site", "trial_location", "area_trial",
                  "ingestion_run", "data_quality_issue")
        with self._connection() as conn:
            counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}  # noqa: S608
            by_registry = dict(conn.execute("SELECT registry, COUNT(*) FROM trial GROUP BY registry").fetchall())
            by_class = dict(
                conn.execute("SELECT location_class, COUNT(*) FROM trial_location GROUP BY location_class").fetchall()
            )
            cities = conn.execute("SELECT COUNT(DISTINCT city_key) FROM area_trial").fetchone()[0]
            version = schema_version(conn)
        return {
            "path": str(self.path),
            "schema_version": version,
            "size_bytes": self.path.stat().st_size if self.path.exists() else 0,
            "counts": counts,
            "trials_by_registry": by_registry,
            "locations_by_class": by_class,
            "distinct_city_keys": cities,
        }

    def descriptor_trial_counts(self, *, limit: int = 60) -> list[tuple[str, str, int]]:
        """
        MeSH descriptors actually carrying trials here, commonest first.

        Drives the crosswalk review worklist: mapping effort should follow trial volume,
        not the alphabet. Counts distinct trials, so a trial tagged with the same
        descriptor twice is not double-counted.
        """
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT mesh_ui, MIN(mesh_label) AS label, COUNT(DISTINCT trial_uid) AS n
                  FROM trial_condition
                 WHERE mesh_ui IS NOT NULL AND mesh_ui <> ''
                 GROUP BY mesh_ui
                 ORDER BY n DESC, mesh_ui
                 LIMIT ?
                """, (int(limit),)).fetchall()
        return [(r["mesh_ui"], r["label"] or "", r["n"]) for r in rows]

    def cause_mappings_for_source(self, source_id: str) -> list:
        """Every reviewed mapping belonging to one source, for building its cause → MeSH table."""
        from ..epidemiology.models import CauseMapping
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM mesh_cause_map WHERE source_id = ? ORDER BY mesh_ui",
                (source_id,)).fetchall()
        return [CauseMapping(**dict(r)) for r in rows]

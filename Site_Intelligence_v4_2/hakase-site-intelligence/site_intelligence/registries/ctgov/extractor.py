"""
ClinicalTrials.gov v2 record → SourceRecord. Raw text only, no interpretation.

Paths verified against real records (NCT00112073, NCT01599442, NCT05356741,
NCT05655195, NCT06388941). Location contacts (names, e-mails, phone numbers)
are deliberately NOT extracted: personal data stays in the raw store only.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...models.enums import Registry
from ...models.source_record import SourceLocation, SourceRecord, SourceSponsor
from ...storage.repository import RawPayload


def _get(data: Mapping[str, Any] | None, *path: str) -> Any:
    current: Any = data
    for key in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def extract_ctgov(payload: Mapping[str, Any], raw: RawPayload) -> SourceRecord:
    protocol = payload.get("protocolSection") or {}
    derived = payload.get("derivedSection") or {}
    ident = protocol.get("identificationModule") or {}
    status = protocol.get("statusModule") or {}
    sponsors_mod = protocol.get("sponsorCollaboratorsModule") or {}
    design = protocol.get("designModule") or {}
    conditions = protocol.get("conditionsModule") or {}
    contacts = protocol.get("contactsLocationsModule") or {}

    sponsors: list[SourceSponsor] = []
    lead = sponsors_mod.get("leadSponsor") or {}
    if _str(lead.get("name")):
        sponsors.append(SourceSponsor(name_raw=lead["name"], type_raw=_str(lead.get("class")), is_lead=True))
    for collaborator in _list(sponsors_mod.get("collaborators")):
        if _str(collaborator.get("name")):
            sponsors.append(SourceSponsor(name_raw=collaborator["name"], type_raw=_str(collaborator.get("class"))))

    meshes = [m for m in _list(_get(derived, "conditionBrowseModule", "meshes")) if isinstance(m, Mapping)]

    locations: list[SourceLocation] = []
    for ordinal, loc in enumerate(_list(contacts.get("locations"))):
        geo = loc.get("geoPoint") or {}
        locations.append(
            SourceLocation(
                ordinal=ordinal,
                facility_raw=_str(loc.get("facility")),
                city_raw=_str(loc.get("city")),
                state_raw=_str(loc.get("state")),
                postcode_raw=_str(loc.get("zip")),
                country_raw=_str(loc.get("country")),
                status_raw=_str(loc.get("status")),
                latitude_raw=geo.get("lat") if isinstance(geo.get("lat"), (int, float)) else None,
                longitude_raw=geo.get("lon") if isinstance(geo.get("lon"), (int, float)) else None,
            )
        )

    org_id = _str(_get(ident, "orgStudyIdInfo", "id"))
    return SourceRecord(
        registry=Registry.CTGOV,
        registry_id_raw=_str(ident.get("nctId")) or raw.registry_id,
        channel=raw.channel,
        source_url=raw.source_url,
        retrieved_at=raw.fetched_at,
        raw_payload_hash=raw.payload_hash,
        registry_last_updated_raw=_str(_get(status, "lastUpdatePostDateStruct", "date")),
        language="en",
        title_raw=_str(ident.get("briefTitle")) or _str(ident.get("officialTitle")),
        sponsors=sponsors,
        overall_status_raw=_str(status.get("overallStatus")),
        study_type_raw=_str(design.get("studyType")),
        phases_raw=[p for p in _list(design.get("phases")) if isinstance(p, str)],
        termination_reason_raw=_str(status.get("whyStopped")),
        condition_texts_raw=[c for c in _list(conditions.get("conditions")) if isinstance(c, str) and c.strip()],
        mesh_terms_raw=[str(m.get("term", "")) for m in meshes],
        mesh_ids_raw=[str(m.get("id", "")) for m in meshes],
        start_date_raw=_str(_get(status, "startDateStruct", "date")),
        primary_completion_date_raw=_str(_get(status, "primaryCompletionDateStruct", "date")),
        completion_date_raw=_str(_get(status, "completionDateStruct", "date")),
        enrollment_count_raw=_str(_get(design, "enrollmentInfo", "count")),
        enrollment_type_raw=_str(_get(design, "enrollmentInfo", "type")),
        completed_participants_raw=_completed_participants(payload),
        completed_period_count_raw=_completed_period_count(payload),
        secondary_ids_raw=[s for s in (_str(x.get("id")) for x in _list(ident.get("secondaryIdInfos"))) if s],
        sponsor_protocol_ids_raw=[org_id] if org_id else [],
        countries_raw=sorted({loc.country_raw for loc in locations if loc.country_raw}),
        locations=locations,
    )


# ── Posted results: participants completing the study ─────────────────────────
# protocolSection carries the protocol; the COMPLETED milestone lives in
# resultsSection.participantFlowModule, present only once results are posted
# (403 of 2,551 stored CT.gov payloads here, 15.8%).
#
# Shape:  participantFlowModule.periods[].milestones[].{type, achievements[].numSubjects}
# `numSubjects` is a STRING and may be "" or non-numeric; arms are summed.
#
# WHICH PERIOD. There is no canonical "completed the trial" number for staged designs.
# NCT01224106 reports Double-Blind {STARTED 797, COMPLETED 552} then an Open-Label
# Extension {STARTED 154, COMPLETED 104}: the last period's 104 is NOT how many finished
# the trial, because only 154 of 552 entered the extension. We therefore take the FIRST
# period — CT.gov's main study phase — and publish ``completed_period_count`` so a reader
# can see when the number is partial. 47 of 60 sampled trials have exactly one period.
_COMPLETED_MILESTONE = "COMPLETED"


def _participant_flow(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    flow = _get(payload, "resultsSection", "participantFlowModule")
    return flow if isinstance(flow, Mapping) else None


def _completed_participants(payload: Mapping[str, Any]) -> str | None:
    flow = _participant_flow(payload)
    if flow is None:
        return None
    periods = _list(flow.get("periods"))
    if not periods:
        return None
    first = periods[0] if isinstance(periods[0], Mapping) else {}
    for milestone in _list(first.get("milestones")):
        if not isinstance(milestone, Mapping):
            continue
        if str(milestone.get("type", "")).strip().upper() != _COMPLETED_MILESTONE:
            continue
        total = 0
        seen = False
        for achievement in _list(milestone.get("achievements")):
            if not isinstance(achievement, Mapping):
                continue
            raw = str(achievement.get("numSubjects", "")).strip()
            if raw.isdigit():
                total += int(raw)
                seen = True
        return str(total) if seen else None
    return None


def _completed_period_count(payload: Mapping[str, Any]) -> str | None:
    flow = _participant_flow(payload)
    if flow is None:
        return None
    periods = _list(flow.get("periods"))
    return str(len(periods)) if periods else None

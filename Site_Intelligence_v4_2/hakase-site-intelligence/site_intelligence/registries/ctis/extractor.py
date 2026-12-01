"""
CTIS ``/retrieve`` record → SourceRecord.

Paths verified on real records (2023-510525-15-00, 2024-513860-25-00,
2024-516010-38-00):

  ctNumber, publishDate, startDateEU, trialRegion
  authorizedApplication.authorizedPartI
      .trialDetails.clinicalTrialIdentifiers.{publicTitle, shortTitle, secondaryIdentifyingNumbers}
      .trialDetails.trialInformation.{trialCategory.trialPhase, trialDuration}
      .medicalConditions[].medicalCondition · .therapeuticAreas[].name
      .sponsors[].{organisation.{name,type,commercial}, primary}
      .rowCountriesInfo[].isoAlpha2Code · .rowSubjectCount
  authorizedApplication.authorizedPartsII[]            one per Member State Concerned
      .recruitmentSubjectCount · .decisionDate · .mscInfo.countryName
      .trialSites[].organisationAddressInfo.{organisation.name, address.*} · .departmentName
  authorizedApplication.{memberStatesConcerned[], eudraCt, trialGlobalEnd}
  events.trialEvents[].{mscName, events[].{notificationType, date}, earlyTerminationReason.name}

Never extracted: MedDRA terms (licensed; trialInformation.medicalCondition.meddraConditionTerms),
personal data (sites' personInfo, phone/e-mail; sponsors' contacts).
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...models.enums import Registry
from ...models.source_record import SourceCountryStatus, SourceLocation, SourceRecord, SourceSponsor
from ...storage.repository import RawPayload

# Public status codes verified on real records against CTIS status texts and notified events:
#   2 = authorised, not started (text "Authorised", no events) · 4 = recruiting
#   5 = recruitment ended · 8 = ended
_CODE_TOKENS = {2: "AUTHORISED", 4: "RECRUITING", 5: "RECRUITMENT_ENDED", 8: "ENDED"}
# most "active" state first: a trial's overall state is the most active of its countries
_ACTIVITY_ORDER = ("RECRUITING", "STARTED", "RECRUITMENT_ENDED", "HALTED", "AUTHORISED")


def _get(data: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(data, Mapping):
            return None
        data = data.get(key)
    return data


def _str(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())  # CTIS free text contains hard line breaks
    return text or None


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def country_state(events: list[Mapping[str, Any]], code: int | None) -> str:
    """CTIS state of one Member State from its notified events (code only as a fallback)."""
    types = [str(e.get("notificationType", "")).upper() for e in events]
    if "EARLY_TERMINATION" in types:
        return "EARLY_TERMINATION"
    if "END_OF_TRIAL" in types:
        return "ENDED"
    halts = [e for e in events if "HALT" in str(e.get("notificationType", "")).upper()]
    restarts = [e for e in events if any(w in str(e.get("notificationType", "")).upper() for w in ("RESTART", "RESUM"))]
    if halts and (not restarts or max(str(e.get("date", "")) for e in halts) > max(str(e.get("date", ""))
                                                                                    for e in restarts)):
        return "HALTED"
    if "END_OF_RECRUITMENT" in types:
        return "RECRUITMENT_ENDED"
    if "START_OF_RECRUITMENT" in types:
        return "RECRUITING"
    if "START_OF_TRIAL" in types:
        return "STARTED"
    if code is not None:
        return _CODE_TOKENS.get(code, f"CODE_{code}")
    return "AUTHORISED"


def overall_state(states: list[str], *, global_end: bool) -> str | None:
    if not states:
        return None
    if global_end:
        return "EARLY_TERMINATION" if all(s == "EARLY_TERMINATION" for s in states) else "ENDED"
    for state in _ACTIVITY_ORDER:
        if state in states:
            return state
    if all(s in ("ENDED", "EARLY_TERMINATION") for s in states):
        return "EARLY_TERMINATION" if all(s == "EARLY_TERMINATION" for s in states) else "ENDED"
    return states[0]  # unrecognised code token: let the vocabulary report it


def _event_date(events: list[Mapping[str, Any]], kind: str) -> str | None:
    dates = sorted(str(e["date"]) for e in events if str(e.get("notificationType", "")).upper() == kind
                   and e.get("date"))
    return dates[0] if dates else None


def extract_ctis(payload: Mapping[str, Any], raw: RawPayload) -> SourceRecord:
    app = payload.get("authorizedApplication") or {}
    part1 = app.get("authorizedPartI") or {}
    identifiers = _get(part1, "trialDetails", "clinicalTrialIdentifiers") or {}
    information = _get(part1, "trialDetails", "trialInformation") or {}
    parts2 = [p for p in _list(app.get("authorizedPartsII")) if isinstance(p, Mapping)]

    # sponsors (organisation only — contacts are personal data)
    sponsors = []
    for sponsor in _list(part1.get("sponsors")):
        org = sponsor.get("organisation") or {}
        name = _str(org.get("name"))
        if name:
            kind = "COMMERCIAL" if org.get("commercial") is True else (_str(org.get("type")) or "NON_COMMERCIAL")
            sponsors.append(SourceSponsor(name_raw=name, type_raw=kind, is_lead=bool(sponsor.get("primary"))))

    # per-country events and states
    events_by_country: dict[str, Mapping[str, Any]] = {}
    for entry in _list(_get(payload, "events", "trialEvents")):
        if isinstance(entry, Mapping) and entry.get("mscName"):
            events_by_country[str(entry["mscName"])] = entry
    codes = {str(m.get("mscName")): m.get("mscPublicStatusCode")
             for m in _list(app.get("memberStatesConcerned")) if isinstance(m, Mapping)}
    part2_by_country = {str(_get(p, "mscInfo", "countryName")): p for p in parts2 if _get(p, "mscInfo", "countryName")}
    countries = list(dict.fromkeys([*codes, *part2_by_country]))

    country_statuses: list[SourceCountryStatus] = []
    states: list[str] = []
    for country in countries:
        entry = events_by_country.get(country, {})
        events = [e for e in _list(entry.get("events")) if isinstance(e, Mapping)]
        code = codes.get(country)
        state = country_state(events, code if isinstance(code, int) else None)
        states.append(state)
        part2 = part2_by_country.get(country, {})
        sites = _list(part2.get("trialSites"))
        country_statuses.append(SourceCountryStatus(
            country_raw=country,
            status_raw=state,
            planned_participants_raw=_str(part2.get("recruitmentSubjectCount")),
            site_count_raw=str(len(sites)) if part2 else None,
            decision_date_raw=_str(part2.get("decisionDate")),
            trial_start_raw=_event_date(events, "START_OF_TRIAL"),
            recruitment_start_raw=_event_date(events, "START_OF_RECRUITMENT"),
            recruitment_end_raw=_event_date(events, "END_OF_RECRUITMENT"),
            trial_end_raw=_event_date(events, "END_OF_TRIAL"),
            early_termination_raw=_event_date(events, "EARLY_TERMINATION"),
            early_termination_reason_raw=_str(_get(entry, "earlyTerminationReason", "name")),
        ))

    # sites (named organisations with addresses), then country-only rows
    locations: list[SourceLocation] = []
    for part2 in parts2:
        country = _str(_get(part2, "mscInfo", "countryName"))
        for site in _list(part2.get("trialSites")):
            info = site.get("organisationAddressInfo") or {}
            address = info.get("address") or {}
            locations.append(SourceLocation(
                ordinal=len(locations),
                facility_raw=_str(_get(info, "organisation", "name")),
                department_raw=_str(site.get("departmentName")),
                address_raw=_str(address.get("oneLine")) or _str(address.get("addressLine1")),
                postcode_raw=_str(address.get("postcode")),
                city_raw=_str(address.get("city")),
                country_raw=_str(address.get("countryName")) or country,
            ))
    countries_with_sites = {loc.country_raw for loc in locations}
    for country in countries:  # Member States whose site list is not (yet) public
        if country not in countries_with_sites:
            locations.append(SourceLocation(ordinal=len(locations), country_raw=country))
    row_codes = [_str(c.get("isoAlpha2Code")) for c in _list(part1.get("rowCountriesInfo")) if isinstance(c, Mapping)]
    for code in row_codes:  # rest of world: planned participants, no site detail in CTIS
        if code:
            locations.append(SourceLocation(ordinal=len(locations), country_raw=code))

    # identifiers
    secondary = _get(identifiers, "secondaryIdentifyingNumbers") or {}
    secondary_ids = [
        _str(_get(secondary, "nctNumber", "number")),
        _str(_get(secondary, "whoUniversalTrialNumber", "number")),
        _str(_get(app, "eudraCt", "eudraCtCode")),
        *(_str(r.get("number") or r.get("registryNumber")) for r in _list(secondary.get("additionalRegistries"))
          if isinstance(r, Mapping)),
    ]

    planned = sum(int(p["recruitmentSubjectCount"]) for p in parts2
                  if isinstance(p.get("recruitmentSubjectCount"), int))
    row_planned = part1.get("rowSubjectCount") if isinstance(part1.get("rowSubjectCount"), int) else 0
    duration = information.get("trialDuration") or {}
    global_end = bool(_list(app.get("trialGlobalEnd")))
    phase_code = _str(_get(information, "trialCategory", "trialPhase"))
    transitioned = _get(app, "eudraCt", "isTransitioned")

    return SourceRecord(
        registry=Registry.CTIS,
        registry_id_raw=_str(payload.get("ctNumber")) or raw.registry_id,
        channel=raw.channel,
        source_url=raw.source_url,
        retrieved_at=raw.fetched_at,
        raw_payload_hash=raw.payload_hash,
        registry_last_updated_raw=_str(payload.get("publishDate")),
        language="en",
        title_raw=_str(identifiers.get("publicTitle")) or _str(identifiers.get("shortTitle")),
        sponsors=sponsors,
        overall_status_raw=overall_state(states, global_end=global_end) or (_str(payload.get("ctStatus")) or "").upper()
        or None,
        study_type_raw="INTERVENTIONAL",
        phases_raw=[phase_code] if phase_code else [],
        is_transition_trial_raw=None if transitioned is None else ("yes" if transitioned else "no"),
        condition_texts_raw=[t for t in (_str(m.get("medicalCondition")) for m in _list(part1.get("medicalConditions"))
                                         if isinstance(m, Mapping)) if t],
        therapeutic_areas_raw=[t for t in (_str(a.get("name")) for a in _list(part1.get("therapeuticAreas"))
                                           if isinstance(a, Mapping)) if t],
        start_date_raw=_str(payload.get("startDateEU")),
        completion_date_raw=_str(duration.get("estimatedGlobalEndDate")) or _str(duration.get("estimatedEndDate")),
        enrollment_count_raw=str(planned + row_planned) if (planned or row_planned) else None,
        enrollment_type_raw="PLANNED",
        secondary_ids_raw=[s for s in secondary_ids if s],
        countries_raw=sorted({c for c in countries} | {c for c in row_codes if c}),
        locations=locations,
        country_statuses=country_statuses,
    )

"""Map canonical domain records onto public API contracts (one direction only)."""
from __future__ import annotations

from collections import Counter

from ..models.enums import LocationClass, Registry, SecondaryIdType
from ..models.trial_record import TrialRecord
from .contracts import (
    ApiPartialDate,
    ConditionOut,
    CountryStatusOut,
    InvestigatorOut,
    LinkedRegistration,
    LocationSummary,
    MissingFieldOut,
    SponsorOut,
    TrialDetailResponse,
    TrialRef,
)
from .links import registry_url, secondary_id_url

# A secondary ID of these types points at another registry's record of the same trial.
_REGISTRY_OF_SECONDARY: dict[SecondaryIdType, Registry] = {
    SecondaryIdType.NCT: Registry.CTGOV,
    SecondaryIdType.EU_CT: Registry.CTIS,
}


def linked_registrations(trial: TrialRecord) -> list[LinkedRegistration]:
    """Other public registrations of this trial, excluding its own registry ID."""
    links: list[LinkedRegistration] = []
    for sid in trial.secondary_ids:
        if _REGISTRY_OF_SECONDARY.get(sid.id_type) is trial.registry and sid.value == trial.registry_id:
            continue
        if sid.id_type in (SecondaryIdType.SPONSOR_PROTOCOL, SecondaryIdType.OTHER):
            continue
        links.append(
            LinkedRegistration(
                id_type=sid.id_type.value,
                registry_id=sid.value,
                url=secondary_id_url(sid.id_type, sid.value),
            )
        )
    return links


def to_trial_ref(trial: TrialRecord) -> TrialRef:
    return TrialRef(
        trial_uid=trial.trial_uid,
        registry=trial.registry,
        registry_id=trial.registry_id,
        url=registry_url(trial.registry, trial.registry_id),
        title=trial.title,
        phases=list(trial.phases),
        recruiting_now=trial.status.recruiting_now,
        lifecycle=trial.status.lifecycle,
        end_reason=trial.status.end_reason,
        recruitment_status=trial.status.recruitment_status,
        enrolled_count=trial.enrollment.count,
        enrolled_type=trial.enrollment.enrollment_type,
        completed_participants_count=trial.enrollment.completed_participants,
        completed_period_count=trial.enrollment.completed_period_count,
        start_date=ApiPartialDate.from_domain(trial.start_date),
        nct_id=trial.nct_id,
        linked_registrations=linked_registrations(trial),
        retrieved_at=trial.provenance.retrieved_at,
    )


def to_trial_detail(trial: TrialRecord) -> TrialDetailResponse:
    counts = Counter(loc.location_class for loc in trial.locations)
    return TrialDetailResponse(
        trial=to_trial_ref(trial),
        sponsors=[
            SponsorOut(
                name=s.name,
                sponsor_class=s.sponsor_class,
                class_source=s.class_source,
                is_lead=s.is_lead,
            )
            for s in trial.sponsors
        ],
        conditions=[
            ConditionOut(
                raw_text=c.raw_text,
                match_tier=c.match_tier,
                mesh_ui=c.mesh_ui,
                mesh_label=c.mesh_label,
            )
            for c in trial.conditions
        ],
        therapeutic_area_branches=list(trial.therapeutic_area_branches),
        enrollment_count=trial.enrollment.count,
        enrollment_type=trial.enrollment.enrollment_type,
        primary_completion_date=ApiPartialDate.from_domain(trial.primary_completion_date),
        completion_date=ApiPartialDate.from_domain(trial.completion_date),
        country_statuses=[
            CountryStatusOut(
                country_iso=cs.country_iso,
                recruiting_now=cs.status.recruiting_now,
                lifecycle=cs.status.lifecycle,
                status_raw=cs.status.raw,
                planned_participants=cs.planned_participants,
                site_count=cs.site_count,
                recruitment_start=ApiPartialDate.from_domain(cs.recruitment_start),
                recruitment_end=ApiPartialDate.from_domain(cs.recruitment_end),
            )
            for cs in trial.country_statuses
        ],
        location_summary=LocationSummary(
            named=counts.get(LocationClass.NAMED, 0),
            masked=counts.get(LocationClass.MASKED, 0),
            country_only=counts.get(LocationClass.COUNTRY_ONLY, 0),
            unplaceable=counts.get(LocationClass.UNPLACEABLE, 0),
        ),
        investigators=[  # contact details are never copied into the public contract
            InvestigatorOut(name=i.name, role=i.role, affiliation=i.affiliation, site_id=i.site_id, orcid=i.orcid)
            for i in trial.investigators
        ],
        missing_fields=[MissingFieldOut(field=m.field, reason=m.reason) for m in trial.missing_fields],
    )

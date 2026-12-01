"""
SourceRecord → canonical TrialRecord (shared by every registry).

Registry-specific codes come from the adapter's ``RegistryVocabulary``;
everything else (dates, countries, cities, sponsors, placeholders,
termination reasons, MeSH) is decided here, once.

Problems in the source never raise: they become ``IssueNote``s (logged to
``data_quality_issue``) and ``MissingField`` entries on the record. Only a
record without a valid registry ID is rejected.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time

from ..models.enums import (
    CanonicalPhase,
    EndReason,
    EnrollmentType,
    GeoPrecision,
    GeoSource,
    InvestigatorRole,
    LocationClass,
    MaskingReason,
    MeshMatchTier,
    MissingReason,
    SecondaryIdType,
    SponsorClass,
)
from ..models.identifiers import (
    canonical_text,
    classify_secondary_id,
    make_city_key,
    make_provisional_site_id,
    normalize_registry_id,
)
from ..models.provenance import Provenance
from ..models.source_record import SourceLocation, SourceRecord
from ..models.trial_record import (
    ConditionRef,
    CountryStatus,
    Enrollment,
    Investigator,
    SecondaryId,
    Sponsor,
    StatusFacets,
    TerminationInfo,
    TrialLocation,
    TrialRecord,
)
from ..models.values import GeoPoint, MissingField
from ..registries.base import AdapterCapabilities, RegistryVocabulary
from .dates import parse_partial_date
from .geography import country_to_iso, normalize_city
from .placeholders import detect_placeholder
from .site_names import site_name_key
from .sponsors import canonical_sponsor_key, infer_sponsor_class
from .termination import classify_termination
from .terminology.matcher import MeshMatcher
from .terminology.therapeutic_area import parse_branches

RECORD_NORMALIZER_VERSION = "1.5.0"  # 1.3 site name keys · 1.4 city aliases · 1.5 site key v4


class IssueType:
    UNMAPPED_STATUS = "UNMAPPED_STATUS"
    UNMAPPED_PHASE = "UNMAPPED_PHASE"
    UNMAPPED_COUNTRY = "UNMAPPED_COUNTRY"
    UNPARSEABLE_DATE = "UNPARSEABLE_DATE"
    UNPARSEABLE_NUMBER = "UNPARSEABLE_NUMBER"
    MESH_UI_NOT_IN_INDEX = "MESH_UI_NOT_IN_INDEX"
    SPONSOR_LABEL_MISMATCH = "SPONSOR_LABEL_MISMATCH"
    NO_MESH_INDEX = "NO_MESH_INDEX"


@dataclass(frozen=True, slots=True)
class IssueNote:
    issue_type: str
    field: str | None = None
    detail: str | None = None


@dataclass
class NormalizationResult:
    trial: TrialRecord
    issues: list[IssueNote] = field(default_factory=list)


@dataclass
class _Context:
    vocab: RegistryVocabulary
    matcher: MeshMatcher | None
    issues: list[IssueNote] = field(default_factory=list)
    missing: dict[str, MissingField] = field(default_factory=dict)
    mismatch_labels: Counter[str] = field(default_factory=Counter)

    def issue(self, issue_type: str, field_: str | None = None, detail: str | None = None) -> None:
        self.issues.append(IssueNote(issue_type, field_, detail))

    def mark_missing(self, path: str, reason: MissingReason, detail: str | None = None) -> None:
        self.missing.setdefault(path, MissingField(field=path, reason=reason, detail=detail))


# ── public entry point ─────────────────────────────────────────────────────
def normalize_record(
    source: SourceRecord,
    vocab: RegistryVocabulary,
    *,
    adapter_version: str,
    matcher: MeshMatcher | None = None,
    capabilities: AdapterCapabilities | None = None,
) -> NormalizationResult:
    ctx = _Context(vocab=vocab, matcher=matcher)
    publishes_pcd = capabilities.publishes_primary_completion if capabilities else True
    registry_id = normalize_registry_id(source.registry, source.registry_id_raw)

    status = _status(ctx, source.overall_status_raw, "status")
    sponsors = _sponsors(ctx, source)
    lead = next((s for s in sponsors if s.is_lead), None)
    lead_name = lead.name if lead else None
    lead_is_industry = None if lead is None or lead.sponsor_class is SponsorClass.UNKNOWN else (
        lead.sponsor_class is SponsorClass.INDUSTRY)
    other_names = [s.name for s in sponsors if not s.is_lead]
    locations = [_location(ctx, loc, lead_name, other_names, lead_is_industry) for loc in source.locations]
    for label, count in ctx.mismatch_labels.items():  # one note per label, not one per site
        ctx.issue(IssueType.SPONSOR_LABEL_MISMATCH, "locations.facility", f"{label} ({count} site(s))")
    country_statuses = _country_statuses(ctx, source)
    conditions = _conditions(ctx, source)
    provenance = Provenance(
        registry=source.registry,
        registry_id=registry_id,
        channel=source.channel,
        source_url=source.source_url,
        retrieved_at=source.retrieved_at,
        adapter_version=adapter_version,
        raw_payload_hash=source.raw_payload_hash,
        registry_last_updated=_last_updated(ctx, source.registry_last_updated_raw),
    )
    parts = dict(
        phases=_phases(ctx, source),
        termination=_termination(source, status, country_statuses),
        start_date=_date(ctx, source.start_date_raw, "start_date", required=True),
        primary_completion_date=_date(ctx, source.primary_completion_date_raw, "primary_completion_date",
                                      required=publishes_pcd),
        completion_date=_date(ctx, source.completion_date_raw, "completion_date", required=False),
        enrollment=_enrollment(ctx, source),
        country_statuses=country_statuses,
    )
    if not publishes_pcd:
        ctx.mark_missing("primary_completion_date", MissingReason.NOT_PROVIDED_BY_REGISTRY)
    for name, value in (("locations", locations), ("sponsors", sponsors), ("conditions", conditions)):
        if not value:
            ctx.mark_missing(name, MissingReason.NOT_REPORTED)

    investigators = _investigators(source, locations)

    trial = TrialRecord(
        provenance=provenance,
        normalizer_version=RECORD_NORMALIZER_VERSION,
        title=source.title_raw,
        sponsors=sponsors,
        status=status,
        is_transition_trial=_yes_no(source.is_transition_trial_raw),
        conditions=conditions,
        therapeutic_area_branches=parse_branches(source.therapeutic_areas_raw),
        secondary_ids=_secondary_ids(source, registry_id),
        locations=locations,
        investigators=investigators,
        missing_fields=sorted(ctx.missing.values(), key=lambda m: m.field),
        **parts,
    )
    return NormalizationResult(trial=trial, issues=ctx.issues)


# ── field helpers ──────────────────────────────────────────────────────────
def _status(ctx: _Context, raw: str | None, field_: str) -> StatusFacets:
    if raw is None:
        ctx.mark_missing(field_, MissingReason.NOT_REPORTED)
        return StatusFacets.unknown()
    triple = ctx.vocab.status.get(RegistryVocabulary.key(raw))
    if triple is None:
        ctx.issue(IssueType.UNMAPPED_STATUS, field_, raw)
        return StatusFacets.unknown(raw)
    recruiting, lifecycle, end_reason = triple
    return StatusFacets(raw=raw, recruiting_now=recruiting, lifecycle=lifecycle, end_reason=end_reason)


def _phases(ctx: _Context, source: SourceRecord) -> list[CanonicalPhase]:
    phases: list[CanonicalPhase] = []
    for raw in source.phases_raw:
        mapped = ctx.vocab.phase.get(RegistryVocabulary.key(raw))
        if mapped is None:
            ctx.issue(IssueType.UNMAPPED_PHASE, "phases", raw)
            continue
        for phase in mapped if isinstance(mapped, tuple) else (mapped,):
            if phase not in phases:
                phases.append(phase)
    if not phases and RegistryVocabulary.key(source.study_type_raw) in ctx.vocab.observational_study_types:
        return [CanonicalPhase.NOT_APPLICABLE]  # observational studies have no phase by design
    if CanonicalPhase.NOT_APPLICABLE in phases and len(phases) > 1:
        ctx.issue(IssueType.UNMAPPED_PHASE, "phases", "NA combined with real phases; NA dropped")
        phases.remove(CanonicalPhase.NOT_APPLICABLE)
    return phases


def _date(ctx: _Context, raw: str | None, field_: str, *, required: bool):
    if raw is None:
        if required:
            ctx.mark_missing(field_, MissingReason.NOT_REPORTED)
        return None
    parsed = parse_partial_date(raw)
    if parsed is None:
        ctx.issue(IssueType.UNPARSEABLE_DATE, field_, raw)
        ctx.mark_missing(field_, MissingReason.PARSE_FAILED, raw)
    return parsed


def _last_updated(ctx: _Context, raw: str | None) -> datetime | None:
    parsed = parse_partial_date(raw) if raw else None
    if raw and parsed is None:
        ctx.issue(IssueType.UNPARSEABLE_DATE, "registry_last_updated", raw)
    return datetime.combine(parsed.value, time.min, tzinfo=UTC) if parsed else None


def _int(ctx: _Context, raw: str | None, field_: str) -> int | None:
    if raw is None:
        return None
    try:
        value = int(float(raw.replace(",", "").strip()))
    except ValueError:
        ctx.issue(IssueType.UNPARSEABLE_NUMBER, field_, raw)
        return None
    if value < 0:
        ctx.issue(IssueType.UNPARSEABLE_NUMBER, field_, raw)
        return None
    return value


def _enrollment(ctx: _Context, source: SourceRecord) -> Enrollment:
    count = _int(ctx, source.enrollment_count_raw, "enrollment.count")
    if count is None:
        ctx.mark_missing("enrollment.count", MissingReason.NOT_REPORTED)
    etype = ctx.vocab.enrollment_type.get(RegistryVocabulary.key(source.enrollment_type_raw), EnrollmentType.UNKNOWN)
    # Posted-results fields: absent for most trials by design, so a missing value is
    # NOT_REPORTED only when the registry publishes results at all. Recording it for
    # every protocol-only trial would drown trial_missing_field in expected absences.
    completed = _int(ctx, source.completed_participants_raw, "enrollment.completed_participants")
    periods = _int(ctx, source.completed_period_count_raw, "enrollment.completed_period_count")
    return Enrollment(count=count, enrollment_type=etype,
                      completed_participants=completed, completed_period_count=periods)


def _sponsors(ctx: _Context, source: SourceRecord) -> list[Sponsor]:
    out: list[Sponsor] = []
    seen: set[str] = set()
    lead_assigned = False
    for s in sorted(source.sponsors, key=lambda s: not s.is_lead):
        key = canonical_sponsor_key(s.name_raw)
        if key in seen:
            continue
        seen.add(key)
        registry_class = ctx.vocab.sponsor_class.get(RegistryVocabulary.key(s.type_raw), SponsorClass.UNKNOWN)
        sponsor_class, class_source = infer_sponsor_class(s.name_raw, registry_class)
        is_lead = s.is_lead and not lead_assigned
        lead_assigned = lead_assigned or is_lead
        out.append(Sponsor(name=s.name_raw, match_key=key, sponsor_class=sponsor_class,
                           class_source=class_source, raw_class=s.type_raw, is_lead=is_lead))
    return out


def _termination(
    source: SourceRecord, status: StatusFacets, countries: Sequence[CountryStatus] = ()
) -> TerminationInfo | None:
    if status.end_reason not in (EndReason.TERMINATED_EARLY, EndReason.WITHDRAWN):
        return None
    reason = source.termination_reason_raw or next(
        (c.termination.reason_raw for c in countries if c.termination and c.termination.reason_raw), None)
    return TerminationInfo(reason_raw=reason, category=classify_termination(reason))


def _yes_no(raw: str | None) -> bool | None:
    key = (raw or "").strip().casefold()
    return True if key in {"yes", "true", "y", "1"} else False if key in {"no", "false", "n", "0"} else None


def _secondary_ids(source: SourceRecord, own_id: str) -> list[SecondaryId]:
    out: list[SecondaryId] = []
    for raw in source.secondary_ids_raw:
        id_type, value = classify_secondary_id(raw)
        if value != own_id:
            out.append(SecondaryId(id_type=id_type, value=value))
    out.extend(SecondaryId(id_type=SecondaryIdType.SPONSOR_PROTOCOL, value=v.strip())
               for v in source.sponsor_protocol_ids_raw if v.strip())
    return out


def _conditions(ctx: _Context, source: SourceRecord) -> list[ConditionRef]:
    """
    Registry-assigned MeSH (ClinicalTrials.gov derived) first; then condition
    texts, which contribute only descriptors the registry did not assign.
    Unmapped texts are kept (once) only when the registry assigned no MeSH —
    otherwise they would add noise next to the registry's own coding.
    """
    branches = parse_branches(source.therapeutic_areas_raw)
    refs: list[ConditionRef] = []
    covered: set[str] = set()

    for ui, term in zip(source.mesh_ids_raw, source.mesh_terms_raw, strict=False):
        ui = ui.strip()
        if not ui:
            continue
        trees: list[str] = []
        if ctx.matcher is not None:
            info = ctx.matcher.index.info(ui)
            if info is None:
                ctx.issue(IssueType.MESH_UI_NOT_IN_INDEX, "conditions", ui)
            else:
                trees, term = list(info.tree_numbers), info.name
        try:
            refs.append(ConditionRef(raw_text=term or ui, match_tier=MeshMatchTier.CTGOV_DERIVED,
                                     mesh_ui=ui, mesh_label=term or None, mesh_tree_numbers=trees))
            covered.add(ui)
        except ValueError:
            ctx.issue(IssueType.MESH_UI_NOT_IN_INDEX, "conditions", f"invalid MeSH id {ui!r}")

    if ctx.matcher is None:
        if source.condition_texts_raw and not refs:
            ctx.issue(IssueType.NO_MESH_INDEX, "conditions", "text conditions stored unmapped")
        refs.extend(ConditionRef(raw_text=t, match_tier=MeshMatchTier.UNMAPPED)
                    for t in source.condition_texts_raw if not covered)
        return refs

    registry_coded = bool(refs)
    for text in source.condition_texts_raw:
        text_refs = ctx.matcher.to_condition_refs(text, branches)
        descriptor_new = [r for r in text_refs if r.mesh_ui is not None and r.mesh_ui not in covered]
        if descriptor_new:  # the text adds a descriptor the registry did not assign
            refs.extend(descriptor_new)
            covered.update(r.mesh_ui for r in descriptor_new if r.mesh_ui)
        elif not registry_coded and not any(r.mesh_ui in covered for r in text_refs if r.mesh_ui):
            refs.append(text_refs[0])  # unmapped / non-disease / branch-only text, kept once
    return refs


def _location(
    ctx: _Context, loc: SourceLocation, lead: str | None, others: Sequence[str], lead_is_industry: bool | None = None
) -> TrialLocation:
    iso = country_to_iso(loc.country_raw)
    if loc.country_raw and iso is None:
        ctx.issue(IssueType.UNMAPPED_COUNTRY, f"locations[{loc.ordinal}].country", loc.country_raw)
    city = normalize_city(loc.city_raw, iso)
    verdict = detect_placeholder(loc.facility_raw, lead_sponsor=lead, other_sponsors=others,
                                 lead_is_industry=lead_is_industry)
    if verdict is not None and verdict.label_mismatch:
        ctx.mismatch_labels[loc.facility_raw or ""] += 1

    status = None
    if loc.status_raw:
        status = _status(ctx, loc.status_raw, f"locations[{loc.ordinal}].status")

    geo = None
    if loc.latitude_raw is not None and loc.longitude_raw is not None:
        try:  # registry coordinates are city centroids (verified for ClinicalTrials.gov)
            geo = GeoPoint(lat=loc.latitude_raw, lon=loc.longitude_raw,
                           precision=GeoPrecision.CITY, source=GeoSource.REGISTRY)
        except ValueError:
            geo = None

    common = dict(
        ordinal=loc.ordinal, facility_raw=loc.facility_raw, department=loc.department_raw,
        address_line=loc.address_raw, postcode=loc.postcode_raw, city_raw=loc.city_raw,
        country_raw=loc.country_raw, status=status,
        sponsor_label_mismatch=bool(verdict and verdict.label_mismatch),
    )
    # no facility AND no city: the registry only told us the country (e.g. CTIS rest-of-world counts)
    not_provided = not (loc.facility_raw or "").strip() and city is None
    unplaced_reason = (MaskingReason.NOT_PROVIDED_BY_REGISTRY if not_provided
                       else verdict.reason if verdict else MaskingReason.NONE)
    if iso is None:
        return TrialLocation(location_class=LocationClass.UNPLACEABLE, masking_reason=unplaced_reason, **common)
    if city is None:
        return TrialLocation(location_class=LocationClass.COUNTRY_ONLY, country_iso=iso,
                             masking_reason=unplaced_reason, **common)
    if verdict is not None:
        return TrialLocation(location_class=LocationClass.MASKED, masking_reason=verdict.reason,
                             city_normalized=city, country_iso=iso, geo=geo, **common)

    facility_norm = canonical_text(loc.facility_raw or "")
    city_key = make_city_key(iso, city)
    name_key = site_name_key(loc.facility_raw or "", city, iso).key
    return TrialLocation(
        location_class=LocationClass.NAMED, masking_reason=MaskingReason.NONE,
        facility_normalized=facility_norm, facility_key=name_key, city_normalized=city, country_iso=iso, geo=geo,
        # site name key + city: spelling, language, site-number and department variants of one
        # organisation share an ID; street addresses are excluded because registries differ in them.
        site_id=make_provisional_site_id(name_key, None, city_key),
        **common,
    )


def _country_statuses(ctx: _Context, source: SourceRecord) -> list[CountryStatus]:
    out: dict[str, CountryStatus] = {}
    for cs in source.country_statuses:
        iso = country_to_iso(cs.country_raw)
        if iso is None:
            ctx.issue(IssueType.UNMAPPED_COUNTRY, "country_statuses", cs.country_raw)
            continue
        field_ = f"country_statuses[{iso}]"
        out[iso] = CountryStatus(
            country_iso=iso,
            status=_status(ctx, cs.status_raw, f"{field_}.status") if cs.status_raw else StatusFacets.unknown(),
            planned_participants=_int(ctx, cs.planned_participants_raw, f"{field_}.planned_participants"),
            site_count=_int(ctx, cs.site_count_raw, f"{field_}.site_count"),
            decision_date=_date(ctx, cs.decision_date_raw, f"{field_}.decision_date", required=False),
            trial_start=_date(ctx, cs.trial_start_raw, f"{field_}.trial_start", required=False),
            recruitment_start=_date(ctx, cs.recruitment_start_raw, f"{field_}.recruitment_start", required=False),
            recruitment_end=_date(ctx, cs.recruitment_end_raw, f"{field_}.recruitment_end", required=False),
            trial_end=_date(ctx, cs.trial_end_raw, f"{field_}.trial_end", required=False),
            early_termination=_date(ctx, cs.early_termination_raw, f"{field_}.early_termination", required=False),
            termination=(TerminationInfo(reason_raw=cs.early_termination_reason_raw,
                                         category=classify_termination(cs.early_termination_reason_raw))
                         if cs.early_termination_raw or cs.early_termination_reason_raw else None),
        )
    return list(out.values())


# ── investigators (no extractor fills SourceRecord.investigators yet) ──────
# Contact details are personal data: they are NEVER copied into the canonical record
# until a lawful basis is approved and this switch is changed deliberately.
COPY_INVESTIGATOR_CONTACTS = False

_ROLE_MAP = {
    "PRINCIPAL_INVESTIGATOR": InvestigatorRole.PRINCIPAL_INVESTIGATOR,
    "PI": InvestigatorRole.PRINCIPAL_INVESTIGATOR,
    "SUB_INVESTIGATOR": InvestigatorRole.SUB_INVESTIGATOR,
    "SUBINVESTIGATOR": InvestigatorRole.SUB_INVESTIGATOR,
    "STUDY_DIRECTOR": InvestigatorRole.STUDY_DIRECTOR,
    "STUDY_CHAIR": InvestigatorRole.STUDY_CHAIR,
    "CONTACT": InvestigatorRole.STUDY_CONTACT,
    "STUDY_CONTACT": InvestigatorRole.STUDY_CONTACT,
}


def _investigators(source: SourceRecord, locations: Sequence[TrialLocation]) -> list[Investigator]:
    by_ordinal = {loc.ordinal: loc for loc in locations}
    out: list[Investigator] = []
    for raw in source.investigators:
        name = " ".join(raw.name_raw.split())
        if not name:
            continue
        role_key = (raw.role_raw or "").strip().upper().replace(" ", "_").replace("-", "_")
        location = by_ordinal.get(raw.location_ordinal) if raw.location_ordinal is not None else None
        out.append(Investigator(
            ordinal=len(out),
            name=name,
            name_key=canonical_text(name),
            role=_ROLE_MAP.get(role_key, InvestigatorRole.OTHER if role_key else InvestigatorRole.UNKNOWN),
            role_raw=raw.role_raw,
            affiliation=raw.affiliation_raw,
            location_ordinal=raw.location_ordinal if location is not None else None,
            site_id=location.site_id if location is not None else None,
            contact=None,  # see COPY_INVESTIGATOR_CONTACTS
        ))
    return out

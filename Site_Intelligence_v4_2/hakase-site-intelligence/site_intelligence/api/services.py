"""
Service layer: domain results → API contracts. No HTTP here, so it is testable directly.

Coordinates come from the registries and are CITY centroids (ClinicalTrials.gov); CTIS
gives none, so CTIS-only sites have no point until a gazetteer is added (roadmap 9b).
Every geo point is labelled with its precision.
"""
from __future__ import annotations

from datetime import UTC, datetime

from .. import ENGINE_VERSION
from ..aggregation.facts import CanonicalTrial
from ..aggregation.rollups import CityRollup, SiteRollup
from ..aggregation.service import AggregationRequest, Aggregator
from ..delivery.contracts import (
    ApiGeoPoint,
    ApiTimeWindow,
    AreaResult,
    AreaSummary,
    GeoJsonPoint,
    MapFeature,
    MapFeatureCollection,
    MapFeatureProperties,
    RecommendRequest,
    RecommendResponse,
    RunMetadata,
    SiteResult,
    SponsorCount,
    TrialRef,
)
from ..delivery.serializers import to_trial_detail, to_trial_ref
from ..linkage.site_resolution import resolve_and_store
from ..models.mesh_tree import tree_number_matches
from ..models.enums import CanonicalPhase, GeoPrecision, MeshMatchTier, Registry, SponsorClass
from ..models.identifiers import EU_CT_PATTERN, NCT_PATTERN, is_valid_trial_uid, make_trial_uid
from ..models.time_window import TimeWindow
from ..normalization.site_names import clean_display_name
from ..normalization.terminology.mesh_index import NLM_ATTRIBUTION
from ..normalization.terminology.text import normalize
from ..scoring.contracts import to_site_result
from ..scoring.ranker import RankedSite, RankRequest, rank_sites
from ..scoring.smaa import DEFAULT_DRAWS, DEFAULT_SEED
from .errors import ApiError, not_found
from .schemas import (
    ConditionOption,
    ConditionSearchResponse,
    MetaResponse,
    RegistryFreshness,
    ReviewPair,
    ReviewQueueResponse,
    SiteDecisionRequest,
    SiteDecisionResponse,
    SiteProfile,
    SiteVariant,
    StoreCounts,
)
from .state import AppState, cache_key

_DISEASE_PREFIXES = ("C", "F03")


def _geo(point: tuple[float, float] | None) -> ApiGeoPoint | None:
    if point is None:
        return None
    lat, lon = point
    return ApiGeoPoint(lat=round(lat, 5), lon=round(lon, 5), precision=GeoPrecision.CITY, source="registry")


# ── indication ─────────────────────────────────────────────────────────────
def resolve_indication(state: AppState, request: RecommendRequest) -> tuple[tuple[str, ...], frozenset[str]]:
    """MeSH UIs as given (with their tree numbers), else the condition text matched to MeSH."""
    uis: list[str] = list(request.mesh_uis)
    if not uis:
        matches = state.matcher.match_all(request.condition_text)
        uis = [m.mesh_ui for m in matches if m.mesh_ui and m.tier is not MeshMatchTier.NON_DISEASE]
        if not uis:
            raise ApiError(422, "condition_not_recognised",
                           f"{request.condition_text!r} does not map to a MeSH disease concept",
                           {"hint": "use GET /v1/conditions/search to choose a concept, then pass meshUis"})
    matcher = state.matcher_or_none()
    trees: list[str] = []
    for ui in uis:
        info = matcher.index.info(ui) if matcher else None
        if matcher and info is None:
            raise ApiError(422, "unknown_mesh_ui", f"{ui} is not in the MeSH index", {"meshUi": ui})
        if info is not None and not info.supplemental:  # supplementary concepts match by UI only
            trees += info.tree_numbers
    return tuple(dict.fromkeys(trees)), frozenset(uis)


# ── recommendations ────────────────────────────────────────────────────────
def recommend(state: AppState, request: RecommendRequest,
              limit: int) -> tuple[RecommendResponse, MapFeatureCollection, bool]:
    """Returns (response, map, served_from_cache). Identical request + unchanged data → same run."""
    data_version = state.repo.data_version()
    # The window must be RESOLVED before it is hashed: request.time_window serialises as null
    # when the caller omits it, while _compute resolves it to TimeWindow() whose anchor_date
    # defaults to today — so an unkeyed default served yesterday's anchor on a cache HIT.
    resolved_window = request.time_window.to_domain() if request.time_window else TimeWindow()
    run_id = cache_key("run", {"request": request.model_dump(mode="json"),
                               "resolvedAnchorDate": resolved_window.anchor_date.isoformat(),
                               "limit": limit}, data_version)
    cached = state.runs.get(run_id)
    if cached is not None:
        return (*cached, True)
    with state.compute:  # bounded number of SMAA computations at once
        cached = state.runs.get(run_id)
        if cached is not None:  # computed by a concurrent identical request meanwhile
            return (*cached, True)
        result = _compute(state, request, limit, run_id)
        state.runs.put(run_id, result)
        return (*result, False)


def _compute(state: AppState, request: RecommendRequest, limit: int,
             run_id: str) -> tuple[RecommendResponse, MapFeatureCollection]:
    trees, uis = resolve_indication(state, request)
    window = request.time_window.to_domain() if request.time_window else TimeWindow()
    ranking = rank_sites(state.repo, RankRequest(
        countries=tuple(request.countries), window=window, tree_prefixes=trees, mesh_uis=uis,
        shortlist_size=request.shortlist_size,
        preferences=tuple((c.more_important, c.less_important) for c in request.weight_constraints),
        draws=DEFAULT_DRAWS, seed=DEFAULT_SEED, phases=tuple(p.value for p in request.phases)))
    aggregation = ranking.aggregation
    trials = aggregation.trials
    shown = ranking.sites[:limit]

    evidence_ids = {r.site.site_id: _evidence_ids(r.site, trials, request.evidence_limit) for r in shown}
    city_keys = list(dict.fromkeys(r.site.city_key for r in shown))
    area_evidence = {k: _area_evidence_ids(aggregation.cities[k], request.evidence_limit)
                     for k in city_keys if k in aggregation.cities}
    records = state.repo.get_trials([cid for ids in (*evidence_ids.values(), *area_evidence.values()) for cid in ids])
    # Alignment is a property of (trial, query), not of the site, so it is stamped once per
    # canonical trial and shared by every site that cites it.
    aligned_ids = {e.canonical_id for r in shown for e in r.site.evidence if e.aligned}
    refs = {cid: to_trial_ref(t).model_copy(update={"aligned": cid in aligned_ids})
            for cid, t in records.items()}
    site_points = state.repo.site_coordinates([r.site.site_id for r in shown])
    city_points = state.repo.city_coordinates(city_keys)

    top_k = ranking.smaa.top_k if ranking.smaa else request.shortlist_size
    sites = [_site_result(r, top_k, site_points.get(r.site.site_id), evidence_ids[r.site.site_id], refs)
             for r in shown]
    related = tuple(dict.fromkeys(t.rsplit(".", 1)[0] for t in trees if "." in t))
    areas = [_area_result(aggregation.cities[k], trials, city_points.get(k), area_evidence.get(k, []), refs, related)
             for k in city_keys if k in aggregation.cities]

    run = RunMetadata(
        run_id=run_id,
        generated_at=datetime.now(UTC),
        engine_version=ENGINE_VERSION,
        registries=sorted({Registry(r) for t in trials.values() for r in t.registries}, key=lambda r: r.value),
        time_window=ApiTimeWindow.from_domain(window),
        time_window_description=window.describe(),
        criteria_enabled=ranking.criteria,
        weight_constraints=list(request.weight_constraints),
        smaa_draws=ranking.smaa.draws if ranking.smaa else DEFAULT_DRAWS,
        smaa_seed=ranking.smaa.seed if ranking.smaa else DEFAULT_SEED,
        mesh_version=(m.index.mesh_version if (m := state.matcher_or_none()) else None),
        data_snapshot_at=_last_run_time(state),
    )
    response = RecommendResponse(run=run, sites=sites, areas=areas)
    return response, _map(run_id, sites, areas, shown)


def _evidence_ids(site: SiteRollup, trials: dict[str, CanonicalTrial], limit: int) -> list[str]:
    """Indication trials first, then most recent start."""
    def key(e):
        trial = trials.get(e.canonical_id)
        start = trial.start.iso() if trial and trial.start else ""
        return (not e.aligned, _neg(start))
    return [e.canonical_id for e in sorted(site.evidence, key=key)[:limit]]


def _area_evidence_ids(city: CityRollup, limit: int) -> list[str]:
    """Recruiting indication trials first — the competition a site would face."""
    ordered = sorted(city.evidence, key=lambda e: (e.recruiting_now != "YES", not e.aligned, -e.weight))
    return [e.canonical_id for e in ordered[:limit]]


def _neg(text: str) -> str:
    return "".join(chr(0x10FFFF - ord(c)) for c in text)


def _site_result(ranked: RankedSite, top_k: int, point, evidence: list[str], refs: dict[str, TrialRef]) -> SiteResult:
    base = to_site_result(ranked, top_k)
    data = base.model_dump()
    data.update(geo=_geo(point), evidence=[refs[c] for c in evidence if c in refs],
                evidence_total=max(ranked.site.trials_all_time, len(evidence)))
    return SiteResult.model_validate(data)


def _area_result(city: CityRollup, trials: dict[str, CanonicalTrial], point, evidence: list[str],
                 refs: dict[str, TrialRef], related: tuple[str, ...]) -> AreaResult:
    """``related``: parent tree numbers of the indication — recruiting trials there are related competition."""
    in_window = [e for e in city.evidence if e.weight > 0]
    phases: dict[CanonicalPhase, int] = {}
    for e in in_window:
        for phase in trials[e.canonical_id].phases:
            phases[CanonicalPhase(phase)] = phases.get(CanonicalPhase(phase), 0) + 1
    competing_related = sum(
        1 for e in city.evidence
        if e.recruiting_now == "YES" and not e.aligned and related and trials[e.canonical_id].matches(related))
    sponsors = sorted(city.sponsors.values(), key=lambda p: (-p.trials, p.key))[:10]
    return AreaResult(
        city_key=city.city_key,
        city_name=city.city_name,
        country_iso=city.country_iso,
        centroid=_geo(point),
        summary=AreaSummary(
            distinct_trials=len(in_window),
            recruiting_trials=city.recruiting_now,
            competing_trials=city.competing_now,
            competing_related_trials=competing_related,
            sponsors=[SponsorCount(name=p.name or p.key, match_key=p.key,
                                   sponsor_class=_sponsor_class(p.sponsor_class), trial_count=p.trials)
                      for p in sponsors],
            phase_distribution=phases,
            named_site_count=city.named_site_count,
            masked_location_count=city.masked_location_count,
        ),
        evidence=[refs[c] for c in evidence if c in refs],
        evidence_total=city.trials_all_time,
    )


def _sponsor_class(value: str | None) -> SponsorClass:
    try:
        return SponsorClass(value) if value else SponsorClass.UNKNOWN
    except ValueError:
        return SponsorClass.UNKNOWN


def _map(run_id: str, sites: list[SiteResult], areas: list[AreaResult],
         shown: list[RankedSite]) -> MapFeatureCollection:
    trials_in_window = {r.site.site_id: sum(1 for e in r.site.evidence if e.weight > 0) for r in shown}
    features = [
        MapFeature(id=f"site:{s.site_id}", geometry=GeoJsonPoint(coordinates=(s.geo.lon, s.geo.lat)),
                   properties=MapFeatureProperties(
                       kind="site", ref_id=s.site_id, name=s.name, country_iso=s.country_iso,
                       precision=s.geo.precision, top_k_acceptability=s.smaa.top_k_acceptability,
                       distinct_trials=trials_in_window.get(s.site_id), recruiting_trials=None))
        for s in sites if s.geo is not None
    ] + [
        MapFeature(id=f"area:{a.city_key}", geometry=GeoJsonPoint(coordinates=(a.centroid.lon, a.centroid.lat)),
                   properties=MapFeatureProperties(
                       kind="area", ref_id=a.city_key, name=a.city_name or a.city_key, country_iso=a.country_iso,
                       precision=a.centroid.precision, distinct_trials=a.summary.distinct_trials,
                       recruiting_trials=a.summary.recruiting_trials,
                       masked_location_count=a.summary.masked_location_count))
        for a in areas if a.centroid is not None
    ]
    return MapFeatureCollection(run_id=run_id, features=features)


def _last_run_time(state: AppState) -> datetime | None:
    finished = [r.finished_at for r in state.repo.recent_runs(20) if r.finished_at]
    return datetime.fromisoformat(max(finished)) if finished else None


# ── areas (without a ranking) ──────────────────────────────────────────────
def areas(state: AppState, request: RecommendRequest, limit: int, sort: str) -> list[AreaResult]:
    data_version = state.repo.data_version()
    resolved_window = request.time_window.to_domain() if request.time_window else TimeWindow()
    key = cache_key("areas", {"request": request.model_dump(mode="json"),
                              "resolvedAnchorDate": resolved_window.anchor_date.isoformat(),
                              "limit": limit, "sort": sort}, data_version)
    cached = state.areas.get(key)
    if cached is not None:
        return cached
    trees, uis = resolve_indication(state, request)
    window = request.time_window.to_domain() if request.time_window else TimeWindow()
    aggregation = Aggregator(state.repo).build(AggregationRequest(
        countries=tuple(request.countries), window=window, tree_prefixes=trees, mesh_uis=uis,
        phases=tuple(p.value for p in request.phases)))
    order = {
        "competition": lambda c: (-c.competing_now, -c.aligned_volume),
        "activity": lambda c: (-c.aligned_volume, -c.volume),
        "recruiting": lambda c: (-c.recruiting_now, -c.volume),
    }[sort]
    chosen = sorted((c for c in aggregation.cities.values() if c.aligned_volume > 0 or c.competing_now > 0),
                    key=order)[:limit]
    evidence = {c.city_key: _area_evidence_ids(c, request.evidence_limit) for c in chosen}
    records = state.repo.get_trials([cid for ids in evidence.values() for cid in ids])
    # Same stamp as the recommendations path: a city's evidence is its trial record, so
    # trials outside the requested indication must be distinguishable in the response.
    aligned_ids = {e.canonical_id for c in chosen for e in c.evidence if e.aligned}
    refs = {cid: to_trial_ref(t).model_copy(update={"aligned": cid in aligned_ids})
            for cid, t in records.items()}
    points = state.repo.city_coordinates([c.city_key for c in chosen])
    related = tuple(dict.fromkeys(t.rsplit(".", 1)[0] for t in trees if "." in t))
    out = [_area_result(c, aggregation.trials, points.get(c.city_key), evidence[c.city_key], refs, related)
           for c in chosen]
    state.areas.put(key, out)
    return out


# ── conditions ─────────────────────────────────────────────────────────────
def search_conditions(state: AppState, query: str, limit: int, all_categories: bool) -> ConditionSearchResponse:
    matcher = state.matcher
    index = matcher.index
    key = normalize(query)
    if not key:
        raise ApiError(422, "empty_query", "the query has no searchable words")

    hits: dict[str, MeshMatchTier | None] = {}
    for match in matcher.match_all(query):
        if match.mesh_ui:
            hits.setdefault(match.mesh_ui, match.tier)

    def eligible(ui: str) -> bool:
        info = index.info(ui)
        return info is not None and (all_categories or any(t.startswith(_DISEASE_PREFIXES) for t in info.tree_numbers))

    starts, contains = [], []
    for ui, name in index.normalized_names().items():      # memoised; see MeshIndex
        if name.startswith(key):
            starts.append((len(name), ui))
        elif f" {key}" in f" {name}":
            contains.append((len(name), ui))
    ordered = list(hits) + [ui for _, ui in sorted(starts)] + [ui for _, ui in sorted(contains)]
    chosen = [ui for ui in dict.fromkeys(ordered) if eligible(ui)][:limit]
    counts = state.repo.condition_trial_counts(chosen)
    matching = state.repo.condition_trial_counts_for_groups(
        _subtree_groups(index, chosen, state.repo.tagged_descriptor_uis()))
    options = [ConditionOption(mesh_ui=ui, label=index.info(ui).name, tree_numbers=list(index.info(ui).tree_numbers),
                               supplemental=index.info(ui).supplemental, match_tier=hits.get(ui),
                               stored_trials=counts.get(ui, 0),
                               matching_trials=matching.get(ui, 0))
               for ui in chosen]
    return ConditionSearchResponse(query=query, mesh_version=index.mesh_version, options=options)


def _subtree_groups(index, uis: list[str], candidates: list[str]) -> dict[str, list[str]]:
    """
    Each descriptor mapped to itself plus every descriptor beneath it in the MeSH tree.

    This mirrors `resolve_indication`, which hands the ranker a descriptor's tree numbers
    and therefore matches descendants. Without it the typeahead advertises a smaller number
    than the search returns — measured here: D003920 Diabetes Mellitus 22 tagged vs 49
    matching, D001943 Breast Neoplasms 243 vs 296.

    ``candidates`` is restricted to descriptors that actually tag a trial — 1,090 of the
    index's 37,652 here — because no other descriptor can change a count. Scanning the full
    vocabulary instead cost 956 ms per keystroke-driven request; this is the same answer.

    Supplementary concepts are grouped by UI alone: they carry their heading's tree numbers,
    so treating one as a subtree root would pull in the whole heading.
    """
    roots = {ui: index.info(ui) for ui in uis}
    groups: dict[str, list[str]] = {ui: [ui] for ui in uis}
    expandable = {ui: info.tree_numbers for ui, info in roots.items()
                  if info is not None and not info.supplemental and info.tree_numbers}
    if not expandable:
        return groups
    for candidate in candidates:
        info = index.info(candidate)
        if info is None or info.supplemental or not info.tree_numbers:
            continue
        for ui, prefixes in expandable.items():
            if candidate == ui:
                continue
            if any(tree_number_matches(tree, prefix)
                   for prefix in prefixes for tree in info.tree_numbers):
                groups[ui].append(candidate)
    return groups


# ── trials and sites ───────────────────────────────────────────────────────
def trial_detail(state: AppState, ref: str):
    ref = ref.strip()
    if is_valid_trial_uid(ref):
        uid = ref
    elif NCT_PATTERN.match(ref.upper()):
        uid = make_trial_uid(Registry.CTGOV, ref)
    elif EU_CT_PATTERN.match(ref):
        uid = make_trial_uid(Registry.CTIS, ref)
    else:
        raise ApiError(422, "invalid_trial_reference", f"{ref!r} is not a trial UID, NCT number or EU CT number")
    trial = state.repo.get_trial(uid)
    if trial is None:
        raise not_found("trial", ref)
    return to_trial_detail(trial)


def site_profile(state: AppState, site_id: str, offset: int, limit: int) -> SiteProfile:
    rows = state.repo.site_rows([site_id])
    if not rows:
        raise not_found("site", site_id)
    canonical = rows[0].canonical_site_id or rows[0].site_id
    members = state.repo.site_group(canonical)
    head = next((m for m in members if m.site_id == canonical), rows[0])
    trial_ids = state.repo.trials_at_sites([m.site_id for m in members])
    page = trial_ids[offset: offset + limit]
    records = state.repo.get_trials(page)
    return SiteProfile(
        site_id=canonical,
        name=clean_display_name(head.display_name),
        city=head.city_key.split("|", 1)[1],
        country_iso=head.country_iso,
        geo=_geo(state.repo.site_coordinates([canonical]).get(canonical)),
        variants=[SiteVariant(site_id=m.site_id, name=m.display_name, resolution=m.resolution, location_count=m.links)
                  for m in sorted(members, key=lambda m: -m.links)],
        registries=sorted({t.registry for t in records.values()}, key=lambda r: r.value),
        trials_total=len(trial_ids),
        offset=offset,
        trials=[to_trial_ref(records[c]) for c in page if c in records],
    )


# ── admin: site review ─────────────────────────────────────────────────────
def review_queue(state: AppState, country: str | None, city: str | None, min_links: int,
                 limit: int) -> ReviewQueueResponse:
    candidates = state.repo.site_candidates(city_key=city, country_iso=country)
    rows = {r.site_id: r for r in state.repo.site_rows([s for c in candidates for s in (c.site_a, c.site_b)])}
    candidates = [c for c in candidates if c.site_a in rows and c.site_b in rows
                  and rows[c.site_a].links + rows[c.site_b].links >= min_links]
    candidates.sort(key=lambda c: -(rows[c.site_a].links + rows[c.site_b].links))

    def variant(site_id: str) -> SiteVariant:
        r = rows[site_id]
        return SiteVariant(site_id=r.site_id, name=r.display_name, resolution=r.resolution, location_count=r.links)

    return ReviewQueueResponse(total=len(candidates), pairs=[
        ReviewPair(city_key=c.city_key, reason=c.reason, shared_words=c.shared.split(),
                   site_a=variant(c.site_a), site_b=variant(c.site_b)) for c in candidates[:limit]])


def decide(state: AppState, request: SiteDecisionRequest) -> SiteDecisionResponse:
    rows = {r.site_id: r for r in state.repo.site_rows([request.site_a, request.site_b])}
    for site_id in (request.site_a, request.site_b):
        if site_id not in rows:
            raise not_found("site", site_id)
    a, b = rows[request.site_a], rows[request.site_b]
    if request.site_a == request.site_b:
        raise ApiError(422, "same_site", "site_a and site_b are the same record")
    if a.city_key != b.city_key:
        raise ApiError(422, "different_cities", "only sites in the same city can be merged",
                       {"siteA": a.city_key, "siteB": b.city_key})
    state.repo.record_site_decision(a.city_key, a.name_key, b.name_key, request.decision, request.note,
                                    name_a=a.display_name, name_b=b.display_name)
    outcome = resolve_and_store(state.repo)
    merged = outcome.canonical[a.site_id] == outcome.canonical[b.site_id]
    return SiteDecisionResponse(site_a=a.site_id, site_b=b.site_id, decision=request.decision, merged=merged,
                                canonical_site_id=outcome.canonical[a.site_id],
                                canonical_sites=outcome.canonical_count, pairs_to_review=len(outcome.candidates))


# ── meta ───────────────────────────────────────────────────────────────────
def meta(state: AppState) -> MetaResponse:
    stats = state.repo.stats()
    runs = state.repo.recent_runs(1000)
    freshness = []
    for registry in (Registry.CTGOV, Registry.CTIS):
        done = [r for r in runs if r.registry == registry.value and r.status == "SUCCEEDED" and r.finished_at]
        latest = max(done, key=lambda r: r.finished_at) if done else None
        freshness.append(RegistryFreshness(
            registry=registry, trials=stats["trials_by_registry"].get(registry.value, 0),
            last_successful_run=datetime.fromisoformat(latest.finished_at) if latest else None,
            watermark=state.repo.last_watermark(registry)))
    site_rows = state.repo.site_rows()
    matcher = state.matcher_or_none()
    return MetaResponse(
        engine_version=ENGINE_VERSION,
        data_version=state.repo.data_version(),
        mesh_version=matcher.index.mesh_version if matcher else None,
        mesh_attribution=NLM_ATTRIBUTION if matcher else None,
        registries=freshness,
        counts=StoreCounts(
            registrations=stats["counts"]["trial"],
            canonical_trials=state.repo.canonical_trial_count(),
            site_records=len(site_rows),
            canonical_sites=len({r.canonical_site_id or r.site_id for r in site_rows}),
            sites_awaiting_review=len(state.repo.site_candidates()),
        ),
    )


__all__ = ["areas", "decide", "meta", "recommend", "resolve_indication", "review_queue", "search_conditions",
           "site_profile", "trial_detail"]

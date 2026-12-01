"""
Canonical trial facts: registrations of one trial merged into one countable unit.

Merge rules
  * status (recruiting / lifecycle / end reason / termination): from the
    registration updated most recently — a stale record must not override a fresh one
  * start date: earliest across registrations; completion dates: latest known
  * phases, MeSH descriptors and tree numbers (incl. CTIS therapeutic-area branches): union
  * lead sponsor: from the status-source registration (falling back to any)
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from ..models.mesh_tree import tree_number_matches
from ..models.enums import (
    PROTOCOL_STATED_TIERS,
    EXCLUSIVE_PHASES,
    PHASE_ORDER,
    CanonicalPhase,
    DatePrecision,
    Lifecycle,
    MeshMatchTier,
    TimeBasis,
)
from ..models.time_window import TimeWindow
from ..models.values import PartialDate
from ..storage.repository import ConditionRow, TrialFactRow

_STATED_TIER_VALUES = frozenset(t.value for t in PROTOCOL_STATED_TIERS)

_ONGOING = {Lifecycle.ONGOING.value, Lifecycle.HALTED.value}


_ACTIVITY = {"YES": 2, "NO": 1, "UNKNOWN": 0}


def partial_date(value: str | None, precision: str | None) -> PartialDate | None:
    if not value or not precision:
        return None
    return PartialDate(value=date.fromisoformat(value[:10]), precision=DatePrecision(precision))


@dataclass(frozen=True)
class CanonicalTrial:
    canonical_id: str
    registrations: tuple[str, ...]
    registries: frozenset[str]
    recruiting_now: str
    lifecycle: str
    end_reason: str
    termination_category: str | None
    phases: tuple[str, ...]
    start: PartialDate | None
    primary_completion: PartialDate | None
    completion: PartialDate | None
    last_updated: str | None
    lead_sponsor_key: str | None
    lead_sponsor_name: str | None
    lead_sponsor_class: str | None
    mesh_uis: frozenset[str]
    tree_numbers: frozenset[str]
    non_disease: bool  # every condition is NON_DISEASE (healthy-volunteer / BE studies)

    @property
    def is_ongoing(self) -> bool:
        return self.lifecycle in _ONGOING

    def weight(self, window: TimeWindow) -> float:
        """Time weight under ``window`` using its configured basis (applied at read time)."""
        if window.basis is TimeBasis.START_DATE:
            return window.weight(self.start)
        if window.basis is TimeBasis.PRIMARY_COMPLETION:
            return window.weight(self.primary_completion)
        if window.basis is TimeBasis.LAST_UPDATE:
            updated = datetime.fromisoformat(self.last_updated) if self.last_updated else None
            return window.weight(updated)
        return window.weight_interval(self.start, self.primary_completion or self.completion,
                                      ongoing=self.is_ongoing)

    def matches(self, tree_prefixes: Iterable[str] = (), mesh_uis: Iterable[str] = ()) -> bool:
        """
        Structural indication match: a condition equal to, or narrower than, the query
        (its tree number starts with a query tree number), or one of the query UIs.
        """
        uis = set(mesh_uis)
        if uis & self.mesh_uis:
            return True
        prefixes = tuple(tree_prefixes)
        return bool(prefixes) and any(
            tree_number_matches(tree, p) for tree in self.tree_numbers for p in prefixes)


def _indication_rows(conds: list[ConditionRow]) -> list[ConditionRow]:
    """
    The condition rows that represent what the trial actually TREATS.

    ClinicalTrials.gov's derived browse list is generated from protocol text, so a concept
    named only as a background condition or an exclusion criterion lands in it. NCT05824975
    is the reference case: a solid-tumour immunotherapy study whose stated conditions are
    entirely oncological, but whose derived list carries "Diabetes Mellitus,
    Insulin-Dependent, 12" — enough to surface it under a diabetes query.

    The rule is PREFER, not EXCLUDE. Measured on the working corpus: only 1,145 of 3,863
    trials (29.6%) carry a descriptor from their own stated conditions, while 2,643 (68.4%)
    carry nothing but derived tags. Discarding the derived tier outright would silence two
    thirds of the corpus, so it is used only when the trial states nothing of its own.
    """
    descriptors = [c for c in conds if c.mesh_ui]
    stated = [c for c in descriptors if c.match_tier in _STATED_TIER_VALUES]
    return stated or descriptors


def _indication_trees(conds: list[ConditionRow]) -> frozenset[str]:
    """
    Tree numbers eligible for a prefix match.

    Supplementary concept records are excluded. An SCR has no tree position of its own and
    inherits its heading's, so a rare genetic subtype answers a query aimed at the common
    disease: C563326 "Diabetes Mellitus, Insulin-Dependent, 12" inherits
    ``C18.452.394.750.124``, which sits beneath the ``C18.452.394.750`` that a D003920 query
    expands to. ``resolve_indication`` already refuses to expand an SCR on the QUERY side
    ("supplementary concepts match by UI only"); this makes the TRIAL side symmetric.

    SCRs still match by UI, so a deliberate search for C563326 itself still finds them.
    MeSH gives descriptors a ``D`` prefix and supplementary records a ``C`` prefix, with no
    exceptions across the 37,652 entries in the shipped index, so the test needs no extra
    column.
    """
    return frozenset(
        tree
        for c in _indication_rows(conds)
        if c.mesh_ui and not c.mesh_ui.startswith("C")
        for tree in c.tree_numbers
    )


def _phases(rows: list[TrialFactRow]) -> tuple[str, ...]:
    found = {p for r in rows for p in r.phases}
    real = found - {p.value for p in EXCLUSIVE_PHASES}
    keep = real or found
    return tuple(p.value for p in PHASE_ORDER if p.value in keep) or (CanonicalPhase.UNKNOWN.value,)


def _freshest(rows: list[TrialFactRow]) -> TrialFactRow:
    """Most recently updated registration; ties broken by the more active status."""
    return max(rows, key=lambda r: (r.registry_last_updated or "", _ACTIVITY.get(r.recruiting_now, 0), r.trial_uid))


def build_canonical_trials(
    trials: Iterable[TrialFactRow], conditions: Iterable[ConditionRow]
) -> tuple[dict[str, CanonicalTrial], dict[str, str]]:
    """Returns (canonical trials by canonical ID, canonical ID by registration UID)."""
    groups: dict[str, list[TrialFactRow]] = defaultdict(list)
    for row in trials:
        groups[row.canonical_trial_id or row.trial_uid].append(row)
    by_trial: dict[str, list[ConditionRow]] = defaultdict(list)
    for cond in conditions:
        by_trial[cond.trial_uid].append(cond)

    canonical: dict[str, CanonicalTrial] = {}
    uid_to_canonical: dict[str, str] = {}
    for cid, rows in groups.items():
        source = _freshest(rows)
        conds = [c for r in rows for c in by_trial.get(r.trial_uid, [])]
        starts = [d for r in rows if (d := partial_date(r.start_date, r.start_precision))]
        pcds = [d for r in rows if (d := partial_date(r.primary_completion_date, r.primary_completion_precision))]
        ends = [d for r in rows if (d := partial_date(r.completion_date, r.completion_precision))]
        sponsor = source if source.lead_sponsor_key else next((r for r in rows if r.lead_sponsor_key), source)
        canonical[cid] = CanonicalTrial(
            canonical_id=cid,
            registrations=tuple(sorted(r.trial_uid for r in rows)),
            registries=frozenset(r.registry for r in rows),
            recruiting_now=source.recruiting_now,
            lifecycle=source.lifecycle,
            end_reason=source.end_reason,
            termination_category=source.termination_category,
            phases=_phases(rows),
            start=min(starts, key=lambda d: d.period_start) if starts else None,
            primary_completion=max(pcds, key=lambda d: d.period_end) if pcds else None,
            completion=max(ends, key=lambda d: d.period_end) if ends else None,
            last_updated=source.registry_last_updated,
            lead_sponsor_key=sponsor.lead_sponsor_key,
            lead_sponsor_name=sponsor.lead_sponsor_name,
            lead_sponsor_class=sponsor.lead_sponsor_class,
            mesh_uis=frozenset(c.mesh_ui for c in _indication_rows(conds) if c.mesh_ui),
            # condition trees + CTIS therapeutic-area branches (a branch only matches queries at or above it)
            tree_numbers=_indication_trees(conds)
            | frozenset(b for r in rows for b in r.therapeutic_area_branches),
            non_disease=bool(conds) and all(c.match_tier == MeshMatchTier.NON_DISEASE.value for c in conds),
        )
        for r in rows:
            uid_to_canonical[r.trial_uid] = cid
    return canonical, uid_to_canonical

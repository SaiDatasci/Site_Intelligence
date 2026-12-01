"""A trial must answer only for what it treats, not for what its protocol mentions.

ClinicalTrials.gov publishes ``derivedSection.conditionBrowseModule.meshes`` — the
"Additional Relevant MeSH Terms" list — generated from protocol text. A concept named only
as a comorbidity or an exclusion criterion lands in it. The reference case is NCT05824975,
a solid-tumour immunotherapy study whose stated conditions are entirely oncological but
whose derived list carries "Diabetes Mellitus, Insulin-Dependent, 12", which was enough to
put it on a diabetes leaderboard.

Two independent mechanisms were at work and both are pinned here:

1. the derived tier being treated as an indication, and
2. supplementary concept records contributing INHERITED tree numbers, so a rare genetic
   subtype answers a query aimed at the common disease.
"""
from __future__ import annotations

import pytest

from site_intelligence.aggregation.facts import _indication_rows, _indication_trees
from site_intelligence.models.enums import MeshMatchTier
from site_intelligence.storage.repository import ConditionRow

DERIVED = MeshMatchTier.CTGOV_DERIVED.value
TOKEN = MeshMatchTier.TOKEN_MATCH.value
EXACT = MeshMatchTier.EXACT_TERM.value


def row(mesh_ui: str | None, tier: str, *trees: str) -> ConditionRow:
    return ConditionRow(trial_uid="CTGOV:NCT1", mesh_ui=mesh_ui, match_tier=tier,
                        tree_numbers=tuple(trees))


# ── rule 1: stated conditions win, but only when there are any ──────────────

def test_derived_rows_are_ignored_when_the_trial_states_its_own_conditions() -> None:
    """NCT05824975 in miniature: oncology stated, diabetes derived."""
    conds = [row("D009369", TOKEN, "C04.588"), row("C563326", DERIVED, "C18.452.394.750.124")]
    assert [c.mesh_ui for c in _indication_rows(conds)] == ["D009369"]


def test_derived_rows_are_kept_when_the_trial_states_nothing() -> None:
    """2,643 of 3,863 trials carry nothing but derived tags; dropping them loses the trial."""
    conds = [row("D003920", DERIVED, "C18.452.394.750"), row("D000544", DERIVED, "C10.228")]
    assert {c.mesh_ui for c in _indication_rows(conds)} == {"D003920", "D000544"}


def test_a_comorbidity_registry_keeps_only_its_stated_condition() -> None:
    """NCT03945968: twelve derived comorbidities, one stated condition."""
    conds = [row(ui, DERIVED) for ui in
             ("D003327", "D000740", "D001249", "D020521", "D004827", "D010300",
              "D001145", "D000544", "D009468", "D003920", "D029424", "D051436")]
    conds.append(row("D006333", TOKEN, "C14.280.434"))
    assert [c.mesh_ui for c in _indication_rows(conds)] == ["D006333"]


def test_several_stated_rows_are_all_kept() -> None:
    conds = [row("D009369", TOKEN), row("D010051", TOKEN), row("D001943", EXACT),
             row("D003920", DERIVED)]
    assert len(_indication_rows(conds)) == 3


def test_rows_without_a_descriptor_do_not_count_as_stated() -> None:
    """An UNMAPPED or branch-only row must not suppress the derived tags."""
    conds = [row(None, MeshMatchTier.UNMAPPED.value), row("D003920", DERIVED, "C18.452")]
    assert [c.mesh_ui for c in _indication_rows(conds)] == ["D003920"]


def test_an_empty_condition_list_stays_empty() -> None:
    assert _indication_rows([]) == []


# ── rule 2: supplementary concepts contribute no tree position ─────────────

def test_supplementary_concepts_contribute_no_tree_numbers() -> None:
    """C563326 inherits C18.452.394.750.124, which sits under a D003920 query prefix."""
    conds = [row("C563326", DERIVED, "C18.452.394.750.124", "C19.246.267")]
    assert _indication_trees(conds) == frozenset()


def test_descriptors_still_contribute_their_trees() -> None:
    conds = [row("D003920", DERIVED, "C18.452.394.750", "C19.246")]
    assert _indication_trees(conds) == {"C18.452.394.750", "C19.246"}


def test_a_supplementary_concept_still_matches_by_ui() -> None:
    """Excluding its trees must not make a deliberate search for the SCR itself fail."""
    conds = [row("C563326", DERIVED, "C18.452.394.750.124")]
    assert [c.mesh_ui for c in _indication_rows(conds)] == ["C563326"]


def test_both_rules_compose() -> None:
    """A stated descriptor alongside a derived SCR: keep the descriptor's trees only."""
    conds = [row("D009369", TOKEN, "C04.588"), row("C563326", DERIVED, "C18.452.394.750.124")]
    assert _indication_trees(conds) == {"C04.588"}


@pytest.mark.parametrize("tier", [TOKEN, EXACT, MeshMatchTier.ENTRY_TERM.value,
                                  MeshMatchTier.ABBREVIATION.value])
def test_every_stated_tier_suppresses_derived_rows(tier: str) -> None:
    conds = [row("D009369", tier, "C04.588"), row("D003920", DERIVED, "C18.452")]
    assert [c.mesh_ui for c in _indication_rows(conds)] == ["D009369"]

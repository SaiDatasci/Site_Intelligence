"""Typeahead counts must match what a search actually returns.

`condition_trial_counts` counts a descriptor's own tag only, but `resolve_indication`
expands a descriptor to its tree numbers and therefore matches descendants. The typeahead
advertised the former while the ranker used the latter, so a parent concept understated its
own result: measured on the working corpus, D003920 Diabetes Mellitus was labelled 22 trials
against 49 matching, and D048909 Diabetes Complications 1 against 5.
"""
from __future__ import annotations

import pytest

from site_intelligence.api.services import _subtree_groups


class _Info:
    def __init__(self, name: str, trees: tuple[str, ...], supplemental: bool = False) -> None:
        self.name, self.tree_numbers, self.supplemental = name, trees, supplemental


class _Index:
    """Minimal stand-in: a parent, two children, a grandchild and an unrelated branch."""

    def __init__(self) -> None:
        self.descriptors = {
            "D_PARENT": _Info("Parent", ("C18.452",)),
            "D_CHILD_A": _Info("Child A", ("C18.452.100",)),
            "D_CHILD_B": _Info("Child B", ("C18.452.200",)),
            "D_GRAND": _Info("Grandchild", ("C18.452.100.050",)),
            "D_SIBLING": _Info("Sibling branch", ("C18.453",)),
            "D_OTHER": _Info("Other category", ("C04.588",)),
            "D_SCR": _Info("Rare concept", ("C18.452",), supplemental=True),
        }

    def info(self, ui: str):
        return self.descriptors.get(ui)


@pytest.fixture()
def index() -> _Index:
    return _Index()


@pytest.fixture()
def candidates(index: _Index) -> list[str]:
    return list(index.descriptors)


def test_a_parent_collects_its_whole_subtree(index, candidates) -> None:
    groups = _subtree_groups(index, ["D_PARENT"], candidates)
    assert set(groups["D_PARENT"]) == {"D_PARENT", "D_CHILD_A", "D_CHILD_B", "D_GRAND"}


def test_a_sibling_branch_is_excluded(index, candidates) -> None:
    """C18.453 must not be swallowed by C18.452 — the prefix-boundary case."""
    assert "D_SIBLING" not in _subtree_groups(index, ["D_PARENT"], candidates)["D_PARENT"]


def test_a_leaf_group_is_just_itself(index, candidates) -> None:
    assert _subtree_groups(index, ["D_GRAND"], candidates)["D_GRAND"] == ["D_GRAND"]


def test_an_unrelated_category_is_excluded(index, candidates) -> None:
    assert "D_OTHER" not in _subtree_groups(index, ["D_PARENT"], candidates)["D_PARENT"]


def test_supplementary_concepts_are_not_pulled_into_a_subtree(index, candidates) -> None:
    """An SCR carries its heading's tree numbers, so including it would double-count."""
    assert "D_SCR" not in _subtree_groups(index, ["D_PARENT"], candidates)["D_PARENT"]


def test_a_supplementary_root_groups_by_ui_alone(index, candidates) -> None:
    """Expanding an SCR by its borrowed tree numbers would return the entire heading."""
    assert _subtree_groups(index, ["D_SCR"], candidates)["D_SCR"] == ["D_SCR"]


def test_unknown_descriptors_survive_as_singletons(index, candidates) -> None:
    assert _subtree_groups(index, ["D_MISSING"], candidates)["D_MISSING"] == ["D_MISSING"]


def test_candidates_bound_the_scan(index) -> None:
    """Only descriptors that tag a trial are passed in; the rest cannot change a count."""
    groups = _subtree_groups(index, ["D_PARENT"], ["D_CHILD_A"])
    assert set(groups["D_PARENT"]) == {"D_PARENT", "D_CHILD_A"}


def test_counts_deduplicate_within_a_group(repo_with_conditions) -> None:
    """A trial tagged with both a parent and its child counts once, not twice."""
    counts = repo_with_conditions.condition_trial_counts_for_groups(
        {"parent": ["D_PARENT", "D_CHILD_A"]})
    assert counts["parent"] == 2          # two distinct trials, not three tag rows


def test_empty_group_counts_zero(repo_with_conditions) -> None:
    assert repo_with_conditions.condition_trial_counts_for_groups({"none": []}) == {"none": 0}


def test_tagged_descriptor_uis_lists_only_used_descriptors(repo_with_conditions) -> None:
    assert set(repo_with_conditions.tagged_descriptor_uis()) == {"D_PARENT", "D_CHILD_A"}

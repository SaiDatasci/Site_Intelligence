"""Regression tests for MeSH tree-number prefix matching.

The bug these pin down: a top-level category prefix ("C", "F") matched nothing, because
`tree.startswith(prefix + ".")` builds "C." and no tree number is written "C.04.588" —
the category letter is glued to the first level, as in "C04.588.614". Every *narrower*
prefix ("C04", "C04.588") worked, so the defect was invisible until someone asked for a
whole category.
"""
import pytest

from site_intelligence.aggregation.facts import tree_number_matches


@pytest.mark.parametrize(
    ("tree", "prefix", "expected"),
    [
        # The regression: a bare category letter must match its descendants.
        ("C04.588.614", "C", True),
        ("F03.615.250", "F", True),
        ("C10.228.140.380", "C", True),
        # Narrower prefixes keep working exactly as before.
        ("C04.588.614", "C04", True),
        ("C04.588.614", "C04.588", True),
        ("C04.588.614", "C04.588.614", True),
        # A different category letter must not match.
        ("C04.588.614", "F", False),
        ("F03.615.250", "C", False),
        # Sibling discrimination: C0 must not swallow C04, and C1 must not swallow C10.
        ("C04.588.614", "C1", False),
        ("C10.228.140", "C1", False),
        ("C10.228.140", "C10", True),
        # A prefix longer than the tree number cannot match.
        ("C04", "C04.588", False),
        # Case and whitespace are normalised, as descriptors arrive from several loaders.
        ("c04.588.614", "C04", True),
        (" C04.588.614 ", "c04", True),
        # Degenerate inputs must be refused rather than matching everything.
        ("C04.588.614", "", False),
        ("", "C04", False),
    ],
)
def test_tree_number_matches(tree: str, prefix: str, expected: bool) -> None:
    assert tree_number_matches(tree, prefix) is expected


def test_category_prefix_is_not_a_substring_test() -> None:
    """"C" must not match "FC04" — matching is on the tree path, not on substrings."""
    assert tree_number_matches("FC04.588", "C") is False

"""
The MeSH tree-number containment rule, in one place.

This lives in ``models`` because it is a domain value rule, and because two layers need
it and must not disagree: ``aggregation.facts`` (does a trial's condition fall under a
requested branch?) and ``normalization.terminology.mesh_index`` (is a descriptor inside a
disease branch?). They previously carried two different hand-rolled prefix tests, and
each was wrong in the opposite direction:

* ``tree.startswith(prefix + ".")`` — missed every top-level category, because the
  category letter has no dot after it: ``"C10.228".startswith("C.")`` is False, so
  ``--tree C`` matched 0 trials of 2,494.
* ``tree.startswith(prefix)`` — over-matched across sibling boundaries, because
  ``"C04.588.614".startswith("C04.58")`` is True although ``C04.58`` is not an ancestor
  of ``C04.588``, and ``"C10.228".startswith("C1")`` is True although ``C1`` is not a
  category at all.

The rule below is the containment test both of those were approximating: ``tree`` is
``prefix`` itself, or ``prefix`` followed by a level separator, with a category letter
counting as its own separator because MeSH glues it to the first level (``C10.228``).
"""
from __future__ import annotations

__all__ = ["tree_number_matches"]


def tree_number_matches(tree: str, prefix: str) -> bool:
    """
    Is ``tree`` the node ``prefix`` or a descendant of it?

    Case and surrounding whitespace are normalised on both sides. Prefixes are user input
    — ``--tree c10`` on the CLI, a copy-pasted value with a trailing space through the API
    — and an unnormalised comparison fails silently, returning an empty result set rather
    than an error.

        >>> tree_number_matches("C10.228.140", "C")        # category letter
        True
        >>> tree_number_matches("C04.588.614", "C04.588")  # ancestor node
        True
        >>> tree_number_matches("C04.588.614", "C04.58")   # sibling boundary
        False
        >>> tree_number_matches("C10.228.140", "C1")       # not a category
        False
    """
    tree, prefix = tree.strip().upper(), prefix.strip().upper()
    if not tree or not prefix:
        return False
    if tree == prefix:
        return True
    if tree.startswith(prefix + "."):
        return True
    if prefix.isalpha():                      # a bare category: "C", "F" — glued to level 1
        return tree.startswith(prefix) and tree[len(prefix):len(prefix) + 1].isdigit()
    return False

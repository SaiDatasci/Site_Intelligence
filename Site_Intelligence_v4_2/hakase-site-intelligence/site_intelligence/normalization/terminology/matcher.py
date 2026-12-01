"""
Multi-tier condition → MeSH matcher.

Tier order (first hit wins):

  0. NON_DISEASE    healthy-volunteer / BE / "not applicable" strings
  1. EXACT_TERM     whole text equals a descriptor name
  2. ENTRY_TERM     whole text equals any synonym (entry term)
  3. ABBREVIATION   whole text is a curated abbreviation ("NSCLC")
  4. TOKEN_MATCH    longest MeSH phrase contained in the text, restricted to
                    disease categories (C, F03) and — when CTIS therapeutic-area
                    branches are known — to those branches.
                    An abbreviation inside the text replaces the phrase result
                    only when it is NARROWER in the MeSH tree
                    ("advanced NSCLC tumours" → NSCLC, not Neoplasms).
  5. ABBREVIATION   no phrase matched, but the text contains one ("relapsed ALL")
  6. BRANCH_ONLY    nothing matched, but the CTIS branch is known (e.g. C04)
  7. UNMAPPED

CTGOV_DERIVED is produced separately via ``from_ctgov_ui`` for descriptor IDs
that ClinicalTrials.gov already assigned.

Ambiguity: a key may map to several descriptors. Candidates are ranked
(inside requested branch → in a disease category → UI order) and ALL are kept
in ``MeshMatch.candidates`` so precision can be audited later.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ...models.enums import MeshMatchTier
from ...models.trial_record import ConditionRef
from .abbreviations import AbbreviationTable, build_table
from .mesh_index import MeshIndex
from .non_disease_rules import is_non_disease
from .text import normalize, tokens

DISEASE_PREFIXES: tuple[str, ...] = ("C", "F03")  # Diseases; Mental Disorders

# Single tokens too generic to stand alone as a TOKEN_MATCH.
_GENERIC_WORDS = (
    "disease", "diseases", "disorder", "disorders", "syndrome", "condition", "conditions",
    "patient", "patients", "participant", "participants", "subject", "subjects",
    "healthy", "volunteer", "volunteers", "study", "trial", "advanced", "metastatic",
    "locally", "chronic", "acute", "severe", "moderate", "mild", "early", "late",
    "primary", "secondary", "recurrent", "refractory", "relapsed", "treatment", "therapy",
    "adult", "adults", "child", "children", "infant", "pediatric", "paediatric", "elderly",
    "type", "stage", "grade", "phase", "positive", "negative", "high", "low", "risk",
    "human", "humans", "male", "female", "men", "women", "solid", "malignant", "benign",
    "expressing", "associated", "induced", "related", "with", "without", "and", "or",
)
# Single tokens shorter than this only match when written as an upper-case acronym
# in the original text ("ALL" yes, "all" no).
MIN_SINGLE_TOKEN_LENGTH = 4
# Abbreviation-like words: 2–7 characters with at least two capitals ("ALL", "NSCLC", "mCRPC", "HFrEF").
_ACRONYM = re.compile(r"\b(?=[A-Za-z0-9]*[A-Z][A-Za-z0-9]*[A-Z])[A-Za-z0-9]{2,7}\b")


@dataclass(frozen=True, slots=True)
class MeshMatch:
    tier: MeshMatchTier
    mesh_ui: str | None = None
    mesh_label: str | None = None
    tree_numbers: tuple[str, ...] = ()
    matched_key: str | None = None
    candidates: tuple[str, ...] = ()
    outside_branch: bool = False  # exact/entry hit outside the CTIS therapeutic area

    @property
    def is_ambiguous(self) -> bool:
        return len(self.candidates) > 1

    def to_condition_ref(self, raw_text: str, branches: Sequence[str] = ()) -> ConditionRef:
        if self.tier is MeshMatchTier.BRANCH_ONLY:
            return ConditionRef(raw_text=raw_text, match_tier=self.tier, mesh_tree_numbers=list(branches))
        if self.mesh_ui is None:
            return ConditionRef(raw_text=raw_text, match_tier=self.tier)
        return ConditionRef(
            raw_text=raw_text,
            match_tier=self.tier,
            mesh_ui=self.mesh_ui,
            mesh_label=self.mesh_label,
            mesh_tree_numbers=list(self.tree_numbers),
        )


class MeshMatcher:
    def __init__(
        self,
        index: MeshIndex,
        *,
        token_prefixes: tuple[str, ...] = DISEASE_PREFIXES,
        generic_words: Iterable[str] = _GENERIC_WORDS,
        max_ngram: int = 8,
        abbreviations: AbbreviationTable | None = None,
    ) -> None:
        self.index = index
        self.abbreviations = abbreviations if abbreviations is not None else build_table(index)
        self.token_prefixes = token_prefixes
        self.generic_keys = frozenset(normalize(w) for w in generic_words)
        self.max_ngram = max(1, min(max_ngram, index.max_key_tokens))

    # ── public API ──────────────────────────────────────────────────────────
    def match(self, text: str | None, branches: Sequence[str] = ()) -> MeshMatch:
        branches = tuple(branches)
        if not text or not text.strip():
            return self._fallback(branches)
        if is_non_disease(text):
            return MeshMatch(tier=MeshMatchTier.NON_DISEASE)

        key = normalize(text)
        if key:
            for tier, table in (
                (MeshMatchTier.EXACT_TERM, self.index.name_keys),
                (MeshMatchTier.ENTRY_TERM, self.index.entry_keys),
            ):
                uids = table.get(key)
                if uids:
                    return self._resolve(tier, uids, branches, key, enforce_branch=False)

            whole_abbrev = self.abbreviations.lookup(key)
            if whole_abbrev:
                return self._resolve(MeshMatchTier.ABBREVIATION, whole_abbrev, branches, key, enforce_branch=False)

            acronym_keys = [normalize(a) for a in _ACRONYM.findall(text)]
            token_hit = self._token_match(tokens(text), branches, frozenset(acronym_keys))
            abbrev_hit = self._abbreviation_in_text(acronym_keys, branches)
            if token_hit is not None and abbrev_hit is not None:
                if self._is_narrower(abbrev_hit.mesh_ui, token_hit.mesh_ui):
                    return abbrev_hit
                return token_hit
            if token_hit is not None:
                return token_hit
            if abbrev_hit is not None:
                return abbrev_hit

        return self._fallback(branches)

    def to_condition_ref(self, text: str, branches: Sequence[str] = ()) -> ConditionRef:
        return self.match(text, branches).to_condition_ref(text, branches)

    def match_all(self, text: str | None, branches: Sequence[str] = ()) -> list[MeshMatch]:
        """
        Every distinct disease mentioned in ``text`` ("T2DM with obesity" → T2DM + Obesity).

        The first element is always the single best match (``match``); further
        descriptors follow in order of appearance. Whole-text hits (exact,
        synonym, abbreviation, non-disease) describe one concept and return a
        single element. Order beyond the first is positional, not clinical.
        """
        branches = tuple(branches)
        primary = self.match(text, branches)
        if primary.tier not in (MeshMatchTier.TOKEN_MATCH, MeshMatchTier.ABBREVIATION) or not text:
            return [primary]
        if primary.tier is MeshMatchTier.ABBREVIATION and normalize(text) == primary.matched_key:
            return [primary]  # the whole text was the abbreviation

        acronym_keys = frozenset(normalize(a) for a in _ACRONYM.findall(text))
        results = [primary]
        seen = {primary.mesh_ui}
        for tier, uids, key in self._all_spans(tokens(text), branches, acronym_keys):
            hit = self._resolve(tier, uids, branches, key, enforce_branch=tier is MeshMatchTier.TOKEN_MATCH)
            if hit.mesh_ui and hit.mesh_ui not in seen and not any(
                self._is_narrower(r.mesh_ui, hit.mesh_ui) for r in results
            ):
                seen.add(hit.mesh_ui)
                results.append(hit)
        return results

    def to_condition_refs(self, text: str, branches: Sequence[str] = ()) -> list[ConditionRef]:
        return [m.to_condition_ref(text, branches) for m in self.match_all(text, branches)]

    def from_ctgov_ui(self, ui: str) -> MeshMatch:
        """Descriptor ID assigned by ClinicalTrials.gov. Unknown IDs (e.g. retired) → UNMAPPED."""
        info = self.index.info(ui.strip())
        if info is None:
            return MeshMatch(tier=MeshMatchTier.UNMAPPED, candidates=(ui.strip(),))
        return MeshMatch(
            tier=MeshMatchTier.CTGOV_DERIVED,
            mesh_ui=ui.strip(),
            mesh_label=info.name,
            tree_numbers=info.tree_numbers,
            candidates=(ui.strip(),),
        )

    # ── internals ───────────────────────────────────────────────────────────
    def _token_match(
        self, toks: list[str], branches: tuple[str, ...], acronyms: frozenset[str] = frozenset()
    ) -> MeshMatch | None:
        """
        Longest-phrase matching. Tokens covered by a longer MeSH phrase of ANY
        category are not re-matched individually: in "hearing aids" the device
        term covers "aids", so the disease abbreviation AIDS cannot fire.
        """
        if not toks:
            return None
        covered: set[int] = set()
        for n in range(min(self.max_ngram, len(toks)), 0, -1):
            found: list[str] = []
            matched_key: str | None = None
            spans: list[range] = []
            for i in range(len(toks) - n + 1):
                span = range(i, i + n)
                if all(j in covered for j in span):
                    continue
                key = " ".join(toks[i : i + n])
                if n == 1 and (
                    key in self.generic_keys
                    or (len(key) < MIN_SINGLE_TOKEN_LENGTH and key not in acronyms)
                ):
                    continue
                uids = self.index.name_keys.get(key) or self.index.entry_keys.get(key)
                if not uids:
                    continue
                spans.append(span)
                disease_uids = [u for u in uids if self.index.in_any_prefix(u, self.token_prefixes)]
                if disease_uids:
                    found.extend(u for u in disease_uids if u not in found)
                    matched_key = matched_key or key
            for span in spans:
                covered.update(span)
            if not found:
                continue
            if branches:
                in_branch = [u for u in found if self.index.in_any_prefix(u, branches)]
                if not in_branch:
                    continue  # longest phrase contradicts the declared branch → try shorter phrases
                found = in_branch
            return self._resolve(MeshMatchTier.TOKEN_MATCH, tuple(found), branches, matched_key, enforce_branch=True)
        return None

    def _all_spans(
        self, toks: list[str], branches: tuple[str, ...], acronyms: frozenset[str]
    ) -> list[tuple[MeshMatchTier, tuple[str, ...], str]]:
        """Non-overlapping disease mentions, longest first, returned in text order."""
        covered: set[int] = set()
        spans: list[tuple[int, MeshMatchTier, tuple[str, ...], str]] = []
        for n in range(min(self.max_ngram, len(toks)), 0, -1):
            claimed: list[range] = []
            for i in range(len(toks) - n + 1):
                span = range(i, i + n)
                if any(j in covered for j in span):
                    continue
                key = " ".join(toks[i : i + n])
                abbrev = self.abbreviations.lookup(key) if n == 1 and key in acronyms else ()
                if n == 1 and not abbrev and (
                    key in self.generic_keys or (len(key) < MIN_SINGLE_TOKEN_LENGTH and key not in acronyms)
                ):
                    continue
                uids = self.index.name_keys.get(key) or self.index.entry_keys.get(key)
                if uids:
                    claimed.append(span)
                    disease = [u for u in uids if self.index.in_any_prefix(u, self.token_prefixes)]
                    if branches:
                        disease = [u for u in disease if self.index.in_any_prefix(u, branches)]
                    if disease:
                        spans.append((i, MeshMatchTier.TOKEN_MATCH, tuple(disease), key))
                elif abbrev:
                    claimed.append(span)
                    spans.append((i, MeshMatchTier.ABBREVIATION, abbrev, key))
            for span in claimed:
                covered.update(span)
        return [(tier, uids, key) for _, tier, uids, key in sorted(spans, key=lambda s: s[0])]

    def _abbreviation_in_text(self, acronym_keys: list[str], branches: tuple[str, ...]) -> MeshMatch | None:
        found: list[str] = []
        first_key: str | None = None
        for key in acronym_keys:
            uids = self.abbreviations.lookup(key)
            if uids:
                found.extend(u for u in uids if u not in found)
                first_key = first_key or key
        if not found:
            return None
        return self._resolve(MeshMatchTier.ABBREVIATION, tuple(found), branches, first_key, enforce_branch=False)

    def _is_narrower(self, candidate: str | None, than: str | None) -> bool:
        """True if ``candidate`` sits strictly below ``than`` in any MeSH tree."""
        a, b = self.index.info(candidate or ""), self.index.info(than or "")
        if a is None or b is None:
            return False
        return any(ta.startswith(tb + ".") for ta in a.tree_numbers for tb in b.tree_numbers)

    def _rank(self, ui: str, branches: tuple[str, ...]) -> tuple[int, int, int, str]:
        outside = 0 if (branches and self.index.in_any_prefix(ui, branches)) else 1
        non_disease = 0 if self.index.in_any_prefix(ui, DISEASE_PREFIXES) else 1
        info = self.index.info(ui)
        supplemental = 1 if info is not None and info.supplemental else 0  # curated descriptors win ties
        return (outside, non_disease, supplemental, ui)

    def _resolve(
        self,
        tier: MeshMatchTier,
        uids: tuple[str, ...] | list[str],
        branches: tuple[str, ...],
        matched_key: str | None,
        *,
        enforce_branch: bool,
    ) -> MeshMatch:
        ranked = sorted(dict.fromkeys(uids), key=lambda u: self._rank(u, branches))
        best = ranked[0]
        info = self.index.info(best)
        outside = bool(branches) and not self.index.in_any_prefix(best, branches)
        if enforce_branch and outside:  # defensive; token path pre-filters
            return self._fallback(branches)
        return MeshMatch(
            tier=tier,
            mesh_ui=best,
            mesh_label=info.name if info else None,
            tree_numbers=info.tree_numbers if info else (),
            matched_key=matched_key,
            candidates=tuple(ranked),
            outside_branch=outside,
        )

    @staticmethod
    def _fallback(branches: tuple[str, ...]) -> MeshMatch:
        if branches:
            return MeshMatch(tier=MeshMatchTier.BRANCH_ONLY)
        return MeshMatch(tier=MeshMatchTier.UNMAPPED)

"""
Site entity resolution — layer 2 (layer 1 is the deterministic name key).

Within ONE city, site records are compared on their DISTINGUISHING words: words
that are not generic (hospital, university, research, …) and occur in the site
names of few CITIES of that country. Counting cities, not records, matters: the
many variants of one institution would otherwise make its own words ("pau",
"ace", "creu") look common, while a hospital-chain brand ("quironsalud") or a
saint's name ("sant") that recurs across cities is correctly not distinguishing —
so two different hospitals of one chain in one city are never merged automatically.

Pair rules, strongest first:
  manual decision (APPROVE / REJECT)               always wins; keyed by name keys,
                                                   so it survives reprocessing
  one side's distinguishing words ⊆ the other's    AUTO_NAME  ("Fundacio ACE" ⊆ "Fundacio ACE Institut Catala")
    — unless the words are identical and the kinds   → review  ("Hospital San Juan" vs "Clínica San Juan")
      of institution differ entirely
  they share distinguishing words, one side is a    AUTO_INSTITUTE (campus policy; undoable by REJECT)
    hospital and the other a research institute     (also used to label subset merges of that kind)
  identical specific words; names differ only by     AUTO_NAME  ("Fundación CITA" / "… CITA Alzheimer")
    descriptive words (alzheimer, research, …)
  they share distinguishing words otherwise        → review queue
  one name's words are all contained in the other, → review queue ("Hospital Clinic" vs
    but the difference is only generic words          "Hospital Clinic i Provincial")

Merges are transitive (union-find). The canonical record of a group is the one
with the most trial links (ties: smallest ID); its display name names the site.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache

from ..models.enums import SiteResolution
from ..normalization.site_names import DESCRIPTIVE_WORDS, GENERIC_WORDS, city_words

DF_SHARE = 0.03      # a word found in more than 3% of a country's cities is not distinguishing…
DF_FLOOR = 2         # …but a word found in only 1–2 cities always is (small countries)
_INSTITUTE_WORDS = frozenset({"institute", "research"})
_STRENGTH = {SiteResolution.AUTO_NAME: 1, SiteResolution.AUTO_INSTITUTE: 2, SiteResolution.MANUAL: 3}


@dataclass(frozen=True, slots=True)
class SiteNode:
    site_id: str
    city_key: str
    country_iso: str
    name_key: str
    display_name: str
    links: int = 0

    @property
    def words(self) -> frozenset[str]:
        """
        Words used for MATCHING: the name key without the site's own city words. Every
        record in a city shares its city, so those words cannot tell two of them apart
        (keys keep them where they carry identity, e.g. "New York University").
        """
        return _matching_words(self.name_key, self.city_key, self.country_iso)


@lru_cache(maxsize=262144)
def _matching_words(name_key: str, city_key: str, country_iso: str) -> frozenset[str]:
    words = frozenset(name_key.split())
    return (words - city_words(city_key.partition("|")[2], country_iso)) or words


@dataclass(frozen=True, slots=True)
class MergeCandidate:
    city_key: str
    site_a: str
    site_b: str
    key_a: str
    key_b: str
    shared: tuple[str, ...]
    reason: str


@dataclass
class ResolutionOutcome:
    canonical: dict[str, str] = field(default_factory=dict)              # site_id → canonical site_id
    resolution: dict[str, SiteResolution] = field(default_factory=dict)  # site_id → how it was assigned
    candidates: list[MergeCandidate] = field(default_factory=list)

    @property
    def canonical_count(self) -> int:
        return len(set(self.canonical.values()))

    def count(self, kind: SiteResolution) -> int:
        return sum(1 for r in self.resolution.values() if r is kind)


def distinguishing_words(nodes: Iterable[SiteNode]) -> dict[str, set[str]]:
    """Per country: the words rare and specific enough to identify an institution."""
    by_country: dict[str, list[SiteNode]] = defaultdict(list)
    for node in nodes:
        by_country[node.country_iso].append(node)
    out: dict[str, set[str]] = {}
    for country, members in by_country.items():
        cities_with: dict[str, set[str]] = defaultdict(set)
        for node in members:
            for word in node.words:
                cities_with[word].add(node.city_key)
        df = Counter({word: len(cities) for word, cities in cities_with.items()})
        limit = max(DF_FLOOR, DF_SHARE * len({n.city_key for n in members}))
        out[country] = {w for w, count in df.items() if w not in GENERIC_WORDS and count <= limit}
    return out


def decision_key(city_key: str, key_a: str, key_b: str) -> tuple[str, str, str]:
    a, b = sorted((key_a, key_b))
    return (city_key, a, b)


def resolve_sites(
    nodes: Iterable[SiteNode], decisions: Mapping[tuple[str, str, str], str] | None = None
) -> ResolutionOutcome:
    nodes = list(nodes)
    decisions = decisions or {}
    distinct = distinguishing_words(nodes)
    parent = {n.site_id: n.site_id for n in nodes}
    joined: dict[str, SiteResolution] = {}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: SiteNode, b: SiteNode, how: SiteResolution) -> None:
        for node in (a, b):
            if _STRENGTH[how] > _STRENGTH.get(joined.get(node.site_id), 0):
                joined[node.site_id] = how
        ra, rb = find(a.site_id), find(b.site_id)
        if ra != rb:
            parent[rb] = ra

    outcome = ResolutionOutcome()
    by_city: dict[str, list[SiteNode]] = defaultdict(list)
    for node in nodes:
        by_city[node.city_key].append(node)

    for city_key, members in by_city.items():
        # manual decisions first (they may join names that share no word at all)
        by_key: dict[str, list[SiteNode]] = defaultdict(list)
        for node in members:
            by_key[node.name_key].append(node)
        for (d_city, key_a, key_b), decision in decisions.items():
            if d_city == city_key and decision == "APPROVE" and key_a in by_key and key_b in by_key:
                union(by_key[key_a][0], by_key[key_b][0], SiteResolution.MANUAL)
        for a, b in _blocked_pairs(members, distinct.get(members[0].country_iso, set())):
            if a.name_key == b.name_key:
                union(a, b, SiteResolution.AUTO_NAME)
                continue
            decision = decisions.get(decision_key(city_key, a.name_key, b.name_key))
            if decision in ("REJECT", "APPROVE"):  # approvals were applied above
                continue
            words = distinct.get(a.country_iso, set())
            da, db = a.words & words, b.words & words
            shared = da & db
            hospital_institute = _is_hospital(a) and _is_institute(b) or _is_hospital(b) and _is_institute(a)
            if da and db and (da <= db or db <= da):
                if da == db and _different_kinds(a, b):  # "Hospital San Juan" vs "Clínica San Juan"
                    outcome.candidates.append(_candidate(city_key, a, b, da, "same name, different kind of "
                                                         f"institution ({_kinds(a)} vs {_kinds(b)})"))
                    continue
                union(a, b, SiteResolution.AUTO_INSTITUTE if hospital_institute else SiteResolution.AUTO_NAME)
            elif shared and hospital_institute:  # campus policy: research institute ↔ its hospital
                union(a, b, SiteResolution.AUTO_INSTITUTE)
            elif _same_specific_words(a, b):  # "Fundación CITA" ≡ "Fundación CITA Alzheimer"
                union(a, b, SiteResolution.AUTO_NAME)
            elif shared:
                outcome.candidates.append(_candidate(city_key, a, b, shared, "shared distinguishing words"))
            elif (a.words <= b.words or b.words <= a.words) and min(len(a.words), len(b.words)) >= 2:
                diff = (a.words ^ b.words)
                outcome.candidates.append(_candidate(city_key, a, b, tuple(sorted(a.words & b.words)),
                                                     f"names differ only by: {' '.join(sorted(diff))}"))

    groups: dict[str, list[SiteNode]] = defaultdict(list)
    for node in nodes:
        groups[find(node.site_id)].append(node)
    for members in groups.values():
        canonical = max(members, key=lambda n: (n.links, -_rank(n.site_id))).site_id
        for node in members:
            outcome.canonical[node.site_id] = canonical
            outcome.resolution[node.site_id] = (SiteResolution.SELF if node.site_id == canonical
                                                else joined.get(node.site_id, SiteResolution.AUTO_NAME))
    # a candidate pair already merged through other links needs no review
    outcome.candidates = [c for c in outcome.candidates
                          if outcome.canonical[c.site_a] != outcome.canonical[c.site_b]]
    return outcome


def _blocked_pairs(members: list[SiteNode], distinct: set[str]):
    """
    Candidate pairs without comparing everything with everything. Every automatic
    rule needs the two names to share a distinguishing word, or one name's words to
    be contained in the other's — which implies sharing the smaller name's rarest
    word. Blocking on those words is therefore complete, and near-linear in practice.
    """
    index: dict[str, list[SiteNode]] = defaultdict(list)
    for node in members:
        for word in node.words:
            index[word].append(node)
    emitted: set[tuple[str, str]] = set()
    for a in sorted(members, key=lambda n: n.site_id):
        if not a.words:
            continue
        rarest = min(a.words, key=lambda w: (len(index[w]), w))
        for word in (a.words & distinct) | {rarest}:
            for b in index[word]:
                if b.site_id == a.site_id:
                    continue
                pair = (a.site_id, b.site_id) if a.site_id < b.site_id else (b.site_id, a.site_id)
                if pair not in emitted:  # a pair may be found from either side; emit it once, in ID order
                    emitted.add(pair)
                    yield (a, b) if a.site_id < b.site_id else (b, a)


# Words naming a KIND of institution. Same name + entirely different kinds → a human decides.
_INSTITUTION_KINDS = frozenset({"hospital", "clinic", "university", "institute", "center", "foundation"})


def _kinds(node: SiteNode) -> str:
    return "/".join(sorted(node.words & _INSTITUTION_KINDS)) or "unspecified"


def _different_kinds(a: SiteNode, b: SiteNode) -> bool:
    kinds_a, kinds_b = a.words & _INSTITUTION_KINDS, b.words & _INSTITUTION_KINDS
    return bool(kinds_a) and bool(kinds_b) and not (kinds_a & kinds_b)


def _same_specific_words(a: SiteNode, b: SiteNode) -> bool:
    """
    Identical non-generic words, and the names differ only by words that describe a
    speciality (alzheimer, research, …) — never by institution-type words, because
    "Hospital San Juan" and "Clínica San Juan" may be different places.
    """
    specific_a, specific_b = a.words - GENERIC_WORDS, b.words - GENERIC_WORDS
    return bool(specific_a) and specific_a == specific_b and (a.words ^ b.words) <= DESCRIPTIVE_WORDS


def _is_institute(node: SiteNode) -> bool:
    """A research-institute name (not itself a hospital name)."""
    return bool(node.words & _INSTITUTE_WORDS) and "hospital" not in node.words


def _is_hospital(node: SiteNode) -> bool:
    return "hospital" in node.words


def _rank(site_id: str) -> int:
    return int(site_id.removeprefix("site_"), 16)


def _candidate(city_key: str, a: SiteNode, b: SiteNode, shared, reason: str) -> MergeCandidate:
    return MergeCandidate(city_key=city_key, site_a=a.site_id, site_b=b.site_id, key_a=a.name_key,
                          key_b=b.name_key, shared=tuple(sorted(shared)), reason=reason)


# ── orchestration over a repository ────────────────────────────────────────
def resolve_and_store(repo) -> ResolutionOutcome:
    """Load site records and review decisions, resolve, and persist the result."""
    from ..storage.repository import SiteCandidateRow

    nodes = [SiteNode(r.site_id, r.city_key, r.country_iso, r.name_key, r.display_name, r.links)
             for r in repo.site_rows()]
    outcome = resolve_sites(nodes, current_decisions(repo.site_decision_rows()))
    repo.save_site_resolution(
        outcome.canonical,
        {sid: kind.value for sid, kind in outcome.resolution.items()},
        [SiteCandidateRow(c.city_key, c.site_a, c.site_b, c.key_a, c.key_b, " ".join(c.shared), c.reason)
         for c in outcome.candidates],
    )
    return outcome


def current_decisions(rows) -> dict[tuple[str, str, str], str]:
    """
    Decisions keyed by name keys under the CURRENT rules: keys are re-derived from the
    raw names stored with each decision, so improving the name rules never loses one.
    Decisions without names (should not happen after migration 0005) keep their stored keys.
    """
    from ..normalization.site_names import site_name_key

    out: dict[tuple[str, str, str], str] = {}
    for row in rows:
        country, _, city = row.city_key.partition("|")
        if row.name_a and row.name_b:
            key_a = site_name_key(row.name_a, city, country).key
            key_b = site_name_key(row.name_b, city, country).key
        else:
            key_a, key_b = row.key_a, row.key_b
        if key_a != key_b:
            out[decision_key(row.city_key, key_a, key_b)] = row.decision
    return out

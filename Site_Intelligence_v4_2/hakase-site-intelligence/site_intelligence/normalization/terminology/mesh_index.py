"""
MeSH lookup index.

Built once per MeSH release from the descriptor XML, saved as gzip JSON
(``data/terminology/mesh_index_<year>.json.gz``), and loaded at runtime.

Two key maps (both use ``text.normalize``):
    name_keys   descriptor names (+ natural-order variant of inverted names) → UIs   → EXACT_TERM
    entry_keys  all other term strings (+ natural-order variants)            → UIs   → ENTRY_TERM

A key can map to several descriptors; the matcher resolves ambiguity.

Supplementary concept records (SCRs, UI "C…", e.g. rare diseases) can be added
from ``suppYYYY.xml``. They are stored alongside descriptors, inherit the tree
numbers of the descriptors they are mapped to, and contribute their names and
terms to ``entry_keys`` (so they match as ENTRY_TERM, never EXACT_TERM).
"""
from __future__ import annotations

import gzip
import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ...models.mesh_tree import tree_number_matches
from .mesh_loader import MeshDescriptor, MeshSupplemental
from .text import NORMALIZER_VERSION, inverted_variant, normalize

INDEX_FORMAT_VERSION = 1
NLM_ATTRIBUTION = (
    "Medical Subject Headings (MeSH) courtesy of the U.S. National Library of Medicine. "
    "This product does not reflect the most current MeSH data unless stated by version."
)


class MeshIndexError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class DescriptorInfo:
    name: str
    tree_numbers: tuple[str, ...]
    mapped_to: tuple[str, ...] = ()   # SCRs only: descriptors the concept is indexed under
    supplemental: bool = False


@dataclass
class MeshIndex:
    mesh_version: str
    descriptors: dict[str, DescriptorInfo]
    name_keys: dict[str, tuple[str, ...]]
    entry_keys: dict[str, tuple[str, ...]]
    meta: dict[str, object] = field(default_factory=dict)

    # ── construction ────────────────────────────────────────────────────────
    @classmethod
    def build(
        cls,
        descriptors: Iterable[MeshDescriptor],
        *,
        mesh_version: str,
        source_file: str | None = None,
        source_sha256: str | None = None,
        supplementals: Iterable[MeshSupplemental] | None = None,
        supplementary_file: str | None = None,
        supplementary_sha256: str | None = None,
    ) -> MeshIndex:
        infos: dict[str, DescriptorInfo] = {}
        names: dict[str, set[str]] = defaultdict(set)
        entries: dict[str, set[str]] = defaultdict(set)
        term_count = 0

        for d in descriptors:
            infos[d.ui] = DescriptorInfo(name=d.name, tree_numbers=tuple(sorted(d.tree_numbers)))
            for key in _keys_for(d.name):
                names[key].add(d.ui)
            for term in d.entry_terms:
                term_count += 1
                for key in _keys_for(term):
                    entries[key].add(d.ui)

        if not infos:
            raise MeshIndexError("cannot build an index from zero descriptors")

        scr_count = scr_unmapped = 0
        for scr in supplementals or ():
            trees = sorted({t for ref in scr.mapped_to if ref in infos for t in infos[ref].tree_numbers})
            infos[scr.ui] = DescriptorInfo(name=scr.name, tree_numbers=tuple(trees),
                                           mapped_to=scr.mapped_to, supplemental=True)
            scr_count += 1
            scr_unmapped += not trees
            for term in (scr.name, *scr.entry_terms):
                for key in _keys_for(term):
                    entries[key].add(scr.ui)

        meta = {
            "format_version": INDEX_FORMAT_VERSION,
            "normalizer_version": NORMALIZER_VERSION,
            "mesh_version": mesh_version,
            "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "descriptor_count": len(infos) - scr_count,
            "entry_term_count": term_count,
            "name_key_count": len(names),
            "entry_key_count": len(entries),
            "source_file": source_file,
            "source_sha256": source_sha256,
            "supplementary_count": scr_count,
            "supplementary_without_tree": scr_unmapped,
            "supplementary_file": supplementary_file,
            "supplementary_sha256": supplementary_sha256,
            "attribution": NLM_ATTRIBUTION,
        }
        return cls(
            mesh_version=mesh_version,
            descriptors=infos,
            name_keys={k: tuple(sorted(v)) for k, v in names.items()},
            entry_keys={k: tuple(sorted(v)) for k, v in entries.items()},
            meta=meta,
        )

    # ── persistence ─────────────────────────────────────────────────────────
    def save(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "meta": self.meta,
            "descriptors": {ui: _info_to_json(info) for ui, info in self.descriptors.items()},
            "name_keys": {k: list(v) for k, v in self.name_keys.items()},
            "entry_keys": {k: list(v) for k, v in self.entry_keys.items()},
        }
        tmp = target.with_suffix(target.suffix + ".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
        tmp.replace(target)  # atomic: readers never see a half-written index
        return target

    @classmethod
    def load(cls, path: str | Path) -> MeshIndex:
        source = Path(path)
        if not source.is_file():
            raise MeshIndexError(f"MeSH index not found: {source} (run: main.py mesh build)")
        with gzip.open(source, "rt", encoding="utf-8") as fh:
            payload = json.load(fh)

        meta = payload.get("meta", {})
        if meta.get("format_version") != INDEX_FORMAT_VERSION:
            raise MeshIndexError(
                f"{source.name}: index format {meta.get('format_version')} != {INDEX_FORMAT_VERSION}; rebuild it"
            )
        if meta.get("normalizer_version") != NORMALIZER_VERSION:
            raise MeshIndexError(
                f"{source.name}: built with normaliser v{meta.get('normalizer_version')}, "
                f"current is v{NORMALIZER_VERSION}; rebuild it"
            )
        return cls(
            mesh_version=str(meta["mesh_version"]),
            descriptors={ui: _info_from_json(d) for ui, d in payload["descriptors"].items()},
            name_keys={k: tuple(v) for k, v in payload["name_keys"].items()},
            entry_keys={k: tuple(v) for k, v in payload["entry_keys"].items()},
            meta=meta,
        )

    # ── queries ─────────────────────────────────────────────────────────────
    def info(self, ui: str) -> DescriptorInfo | None:
        return self.descriptors.get(ui)

    def normalized_names(self) -> dict[str, str]:
        """
        ``ui -> normalize(name)``, built once and reused.

        The typeahead scans every descriptor name on every request. Normalising 37,652 names
        per keystroke measured 369 ms, which is most of the search latency; the names cannot
        change for a loaded index, so the result is memoised. Matching semantics are
        untouched — this only avoids recomputing the same strings.
        """
        cached = getattr(self, "_normalized_names", None)
        if cached is None:
            cached = {ui: normalize(info.name) for ui, info in self.descriptors.items()}
            object.__setattr__(self, "_normalized_names", cached)
        return cached

    def in_any_prefix(self, ui: str, prefixes: Iterable[str]) -> bool:
        """
        True if any tree number of ``ui`` sits at or under one of ``prefixes``
        (e.g. "C", "F03", "C04").

        Uses the shared containment rule rather than a bare ``str.startswith``: the
        latter crossed sibling boundaries, matching C04.588.614 against the prefix
        C04.58, and matched C10.228 against "C1", which is not a category.
        """
        info = self.descriptors.get(ui)
        if info is None:
            return False
        return any(tree_number_matches(t, p) for p in prefixes for t in info.tree_numbers)

    @property
    def max_key_tokens(self) -> int:
        longest = 0
        for key in (*self.name_keys, *self.entry_keys):
            longest = max(longest, key.count(" ") + 1)
        return longest


def _keys_for(term: str) -> set[str]:
    keys = {normalize(term)}
    inverted = inverted_variant(term)
    if inverted:
        keys.add(normalize(inverted))
    keys.discard("")
    return keys


def _info_to_json(info: DescriptorInfo) -> dict[str, object]:
    data: dict[str, object] = {"name": info.name, "trees": list(info.tree_numbers)}
    if info.supplemental:
        data["supp"] = True
        data["mapped"] = list(info.mapped_to)
    return data


def _info_from_json(data: dict) -> DescriptorInfo:
    return DescriptorInfo(name=data["name"], tree_numbers=tuple(data["trees"]),
                          mapped_to=tuple(data.get("mapped", ())), supplemental=bool(data.get("supp", False)))

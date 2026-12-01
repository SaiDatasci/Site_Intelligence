"""
Streaming loader for NLM MeSH descriptor XML (``descYYYY.xml`` or ``.xml.gz``).

Memory stays flat: each ``<DescriptorRecord>`` is parsed, converted and then
cleared from the tree. Only three things are read per record, by explicit path:

    DescriptorUI
    DescriptorName/String
    TreeNumberList/TreeNumber
    ConceptList/Concept/TermList/Term/String      (all terms of all concepts)

Strings elsewhere in the record (allowable qualifiers, pharmacological
actions, see-related descriptors, previous indexing, …) belong to OTHER
descriptors and are deliberately ignored.

Source: U.S. National Library of Medicine (NLM). MeSH data are provided free
of charge; users must acknowledge NLM as the source and state the MeSH
version used. See https://www.nlm.nih.gov/databases/download/terms_and_conditions_mesh.html
"""
from __future__ import annotations

import gzip
import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

_YEAR_IN_NAME = re.compile(r"(?:desc|supp)(\d{4})", re.IGNORECASE)
_RECORD_TAG = "DescriptorRecord"
_SUPP_RECORD_TAG = "SupplementalRecord"

# SCRClass attribute of supplementary concept records.
SCR_CLASS_CHEMICAL = "1"
SCR_CLASS_PROTOCOL = "2"
SCR_CLASS_DISEASE = "3"      # rare diseases — the class ClinicalTrials.gov condition coding uses
SCR_CLASS_ORGANISM = "4"
DEFAULT_SCR_CLASSES: frozenset[str] = frozenset({SCR_CLASS_DISEASE})


@dataclass(frozen=True, slots=True)
class MeshDescriptor:
    ui: str
    name: str
    tree_numbers: tuple[str, ...]
    entry_terms: tuple[str, ...]  # every term string except the descriptor name itself


@dataclass(frozen=True, slots=True)
class MeshSupplemental:
    """
    A Supplementary Concept Record (UI starts with "C"). SCRs have no tree
    numbers of their own; ``mapped_to`` lists the descriptors they are indexed
    under ("heading mapped to"), from which tree positions are inherited.
    """

    ui: str
    name: str
    scr_class: str
    mapped_to: tuple[str, ...]
    entry_terms: tuple[str, ...]


class MeshLoadError(RuntimeError):
    pass


def _open(path: Path) -> IO[bytes]:
    with path.open("rb") as probe:
        magic = probe.read(2)
    return gzip.open(path, "rb") if magic == b"\x1f\x8b" else path.open("rb")


def detect_mesh_version(path: Path) -> str | None:
    """'2026' from 'desc2026.xml' / 'desc2026.xml.gz'; None if the name has no year."""
    match = _YEAR_IN_NAME.search(path.name)
    return match.group(1) if match else None


def file_sha256(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _text(element: ET.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    value = element.text.strip()
    return value or None


def _descriptor_from(record: ET.Element) -> MeshDescriptor | None:
    ui = _text(record.find("DescriptorUI"))
    name = _text(record.find("DescriptorName/String"))
    if not ui or not name:
        return None

    trees = tuple(
        t for el in record.findall("TreeNumberList/TreeNumber") if (t := _text(el)) is not None
    )

    seen = {name.casefold()}
    entries: list[str] = []
    for term_el in record.findall("ConceptList/Concept/TermList/Term/String"):
        term = _text(term_el)
        if term and term.casefold() not in seen:
            seen.add(term.casefold())
            entries.append(term)

    return MeshDescriptor(ui=ui, name=name, tree_numbers=trees, entry_terms=tuple(entries))


def iter_descriptors(path: str | Path) -> Iterator[MeshDescriptor]:
    """Yield descriptors one by one from a MeSH descriptor XML file."""
    source = Path(path)
    if not source.is_file():
        raise MeshLoadError(f"MeSH file not found: {source}")

    with _open(source) as fh:
        context = ET.iterparse(fh, events=("start", "end"))
        root: ET.Element | None = None
        found_any = False
        try:
            for event, element in context:
                if root is None and event == "start":
                    root = element
                    if root.tag != "DescriptorRecordSet":
                        raise MeshLoadError(
                            f"{source.name}: expected <DescriptorRecordSet>, found <{root.tag}>. "
                            "Is this the descriptor file (descYYYY.xml)?"
                        )
                if event == "end" and element.tag == _RECORD_TAG:
                    descriptor = _descriptor_from(element)
                    if descriptor is not None:
                        found_any = True
                        yield descriptor
                    root.clear()  # free everything parsed so far
        except ET.ParseError as exc:
            raise MeshLoadError(f"{source.name}: malformed XML ({exc})") from exc

    if not found_any:
        raise MeshLoadError(f"{source.name}: no DescriptorRecord elements found")


def _supplemental_from(record: ET.Element) -> MeshSupplemental | None:
    ui = _text(record.find("SupplementalRecordUI"))
    name = _text(record.find("SupplementalRecordName/String"))
    if not ui or not name:
        return None
    mapped: list[str] = []
    for el in record.findall("HeadingMappedToList/HeadingMappedTo/DescriptorReferredTo/DescriptorUI"):
        ref = _text(el)
        if ref:
            ref = ref.lstrip("*")  # "*D009369" marks the main heading
            if ref not in mapped:
                mapped.append(ref)
    seen = {name.casefold()}
    entries: list[str] = []
    for term_el in record.findall("ConceptList/Concept/TermList/Term/String"):
        term = _text(term_el)
        if term and term.casefold() not in seen:
            seen.add(term.casefold())
            entries.append(term)
    return MeshSupplemental(ui=ui, name=name, scr_class=record.get("SCRClass", ""),
                            mapped_to=tuple(mapped), entry_terms=tuple(entries))


def iter_supplementals(
    path: str | Path, *, classes: frozenset[str] | None = DEFAULT_SCR_CLASSES
) -> Iterator[MeshSupplemental]:
    """
    Yield supplementary concept records from ``suppYYYY.xml(.gz)``.
    ``classes`` filters by SCRClass (default: rare diseases only); None keeps all.
    """
    source = Path(path)
    if not source.is_file():
        raise MeshLoadError(f"MeSH supplementary file not found: {source}")
    with _open(source) as fh:
        context = ET.iterparse(fh, events=("start", "end"))
        root: ET.Element | None = None
        try:
            for event, element in context:
                if root is None and event == "start":
                    root = element
                    if root.tag != "SupplementalRecordSet":
                        raise MeshLoadError(
                            f"{source.name}: expected <SupplementalRecordSet>, found <{root.tag}>. "
                            "Is this the supplementary concept file (suppYYYY.xml)?"
                        )
                if event == "end" and element.tag == _SUPP_RECORD_TAG:
                    if classes is None or element.get("SCRClass", "") in classes:
                        scr = _supplemental_from(element)
                        if scr is not None:
                            yield scr
                    root.clear()
        except ET.ParseError as exc:
            raise MeshLoadError(f"{source.name}: malformed XML ({exc})") from exc

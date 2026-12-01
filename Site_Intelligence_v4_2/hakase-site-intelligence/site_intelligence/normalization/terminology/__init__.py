"""
Open-taxonomy condition normalisation (MeSH canonical; no licensed vocabularies).

Typical use::

    index = MeshIndex.load("data/terminology/mesh_index_2026.json.gz")
    matcher = MeshMatcher(index)
    ref = matcher.to_condition_ref("Ovarian Neoplasms", branches=["C04"])
"""
from .abbreviations import AbbreviationRow, AbbreviationTable, build_table, read_rows
from .matcher import DISEASE_PREFIXES, MeshMatch, MeshMatcher
from .mesh_index import NLM_ATTRIBUTION, DescriptorInfo, MeshIndex, MeshIndexError
from .mesh_loader import MeshDescriptor, MeshLoadError, detect_mesh_version, iter_descriptors
from .non_disease_rules import is_non_disease
from .text import NORMALIZER_VERSION, normalize, tokens
from .therapeutic_area import parse_branches

__all__ = [
    "AbbreviationRow", "AbbreviationTable", "build_table", "read_rows",
    "DISEASE_PREFIXES", "MeshMatch", "MeshMatcher", "NLM_ATTRIBUTION", "DescriptorInfo",
    "MeshIndex", "MeshIndexError", "MeshDescriptor", "MeshLoadError", "detect_mesh_version",
    "iter_descriptors", "is_non_disease", "NORMALIZER_VERSION", "normalize", "tokens",
    "parse_branches",
]

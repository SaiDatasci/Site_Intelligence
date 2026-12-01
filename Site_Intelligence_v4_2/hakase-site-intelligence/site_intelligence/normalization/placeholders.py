"""
Detect masked facility names.

Three shapes seen in real registry data:
  * sponsor placeholders  "Novartis Investigative Site", "Pfizer Investigational Site"
  * numbered placeholders "Investigational site number #100", "Site 104", "Study Site 12"
  * generic placeholders  "Research Site", "Local Institution", "Clinical Research Site"

Rules (tuned on real records):
  * only names ending in "site" qualify — "Research Center" is a real facility type;
  * "<X> Investigational/Investigative Site" (label ≤ 3 words) is always masked;
    it is a sponsor placeholder if X names a sponsor, otherwise flagged as a mismatch;
  * "<X> Clinical/Research/Study/Trial Site" is masked only if X names a sponsor AND the
    lead sponsor is not known to be non-industry (an academic sponsor's own "Mayo Clinic
    Research Site" is a real facility);
  * "names a sponsor" = same canonical key or first word after alias resolution
    ("GSK" ↔ "GlaxoSmithKline" via the alias table), or the label is the sponsor's
    initials ("BMS" ↔ "Bristol-Myers Squibb") — shared generic words such as
    "alzheimer" or "research" never count.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..models.enums import MaskingReason
from .sponsors import canonical_sponsor_key, sponsor_initials, sponsor_match_key

_GENERIC = re.compile(
    r"^\s*(investigational|investigative|clinical|research|study|trial|clinical research|clinical study"
    r"|clinical trial|local|recruiting|unnamed)?\s*(site|institution|center|centre|facility|location)s?"
    r"(\s*(number|no\.?|nr\.?|n°)?\s*#?\s*[a-z]?\d+[a-z]?)?\s*$",
    re.IGNORECASE,
)
# "<label> <descriptor> site": descriptor decides how strong the evidence is.
_SPONSOR_SHAPE = re.compile(
    r"^\s*(?P<label>.+?)\s+(?P<descriptor>investigative|investigational|clinical|research|study|trial)\s+"
    r"sites?(\s*#?\s*\d+)?\s*$",
    re.IGNORECASE,
)
_STRONG_DESCRIPTORS = frozenset({"investigative", "investigational"})  # never part of a real facility name
_MAX_LABEL_TOKENS = 3
_NUMERIC_ONLY = re.compile(r"^\s*#?\s*\d+\s*$")
_TEXTUAL_PLACEHOLDERS = frozenset({"for additional information", "contact", "tbd", "to be determined", "n/a", "na"})


@dataclass(frozen=True, slots=True)
class PlaceholderVerdict:
    reason: MaskingReason
    label_mismatch: bool = False  # placeholder names a company other than the lead sponsor


def detect_placeholder(
    facility: str | None,
    *,
    lead_sponsor: str | None,
    other_sponsors: Sequence[str] = (),
    lead_is_industry: bool | None = None,
) -> PlaceholderVerdict | None:
    """Return why a facility name is masked, or None if it looks like a real facility."""
    if facility is None or not facility.strip():
        return PlaceholderVerdict(MaskingReason.EMPTY_NAME)
    text = facility.strip()
    if _NUMERIC_ONLY.match(text) or text.casefold().strip(" .:") in _TEXTUAL_PLACEHOLDERS:
        return PlaceholderVerdict(MaskingReason.GENERIC_PLACEHOLDER)
    if _GENERIC.match(text):
        return PlaceholderVerdict(MaskingReason.GENERIC_PLACEHOLDER)

    shape = _SPONSOR_SHAPE.match(text)
    if shape:
        label = shape.group("label")
        label_key = sponsor_match_key(label)
        if len(label_key.split()) <= _MAX_LABEL_TOKENS:
            strong = shape.group("descriptor").casefold() in _STRONG_DESCRIPTORS
            # an academic sponsor's own "X Research Site" is a real facility, not an anonymised one
            weak_allowed = strong or lead_is_industry is not False
            if weak_allowed and _names_company(label, lead_sponsor):
                return PlaceholderVerdict(MaskingReason.SPONSOR_PLACEHOLDER)
            if any(_names_company(label, s) for s in other_sponsors):
                return PlaceholderVerdict(MaskingReason.SPONSOR_PLACEHOLDER, label_mismatch=True)
            if strong:  # e.g. "GSK Investigational Site" while the sponsor is listed as GlaxoSmithKline
                return PlaceholderVerdict(MaskingReason.SPONSOR_PLACEHOLDER, label_mismatch=True)
    return None


def _names_company(label: str, sponsor: str | None) -> bool:
    if not sponsor or not label.strip():
        return False
    label_key, sponsor_key = canonical_sponsor_key(label), canonical_sponsor_key(sponsor)
    if not label_key or not sponsor_key:
        return False
    if label_key == sponsor_key or label_key.split()[0] == sponsor_key.split()[0]:
        return True
    compact = sponsor_match_key(label).replace(" ", "")
    return 2 <= len(compact) <= 5 and compact == sponsor_initials(sponsor)

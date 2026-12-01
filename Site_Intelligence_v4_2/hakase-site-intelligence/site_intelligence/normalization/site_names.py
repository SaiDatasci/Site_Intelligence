"""
Deterministic site name key — layer 1 of site entity resolution.

Built from the real variants of three Barcelona centres (Fundació ACE, Hospital
Clínic, Hospital de la Santa Creu i Sant Pau), which were split across ~55 records:

  accents / case            "Fundació" "Fundacio" "Fundación" "FUNDACIÓ"
  sponsor site numbers      "( Site 1204)" "/ID# 152643" "Site 6003" trailing "Clinical Site"
  departments               "; Servicio de Neurología" "Neurology (Memory Unit) - Hospital …"
  abbreviations             "Hosp" "Fund." "Inst. Cat. Neuroc."
  languages                 Fundació/Fundación/Foundation · Institut/Instituto · Clínic/Clínico
  the site's own city       "Hospital Clinic de Barcelona" ≡ "Hospital Clinic"
  appended addresses        "… Gran via de Carles III, 85 bis"

Names identical after these rules share a key, hence a site ID. Variants that differ
in real words ("Hospital Clinic" vs "Hospital Clinic i Provincial") are handled by
layer 2 (``linkage.site_resolution``), which can ask a human.
Changing any rule changes keys: bump ``SITE_KEY_VERSION`` and reprocess.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from .geography import city_aliases_of

SITE_KEY_VERSION = "4"

# word → canonical word (multilingual generic words, abbreviations, frequent typos)
_CANON: dict[str, str] = {}
for canonical, variants in {
    "foundation": ("fundacio fundacion fundacia fundacao fondazione fondation stiftung foundation fund fundac "
                   "fundazioa fundazio findazioa"),  # findazioa: a real typo of the Basque word
    "hospital": ("hospital hosp hopital hopitaux ospedale ospedaliera ospedaliero hospitalario hospitalaria "
                 "hospitales hospitals krankenhaus ziekenhuis szpital nemocnice nemocnica sjukhus sygehus "
                 "sykehus bolnica spital"),
    "clinic": "clinic clinics clinica clinico clinique klinik klinikum kliniek klinika clin",
    "university": ("university universitat universidad universitario universitaria universitari universitaris "
                   "universite universita universitair universitaire universidade universitario univ uni"),
    "group": "group grupo grup gruppo groupe gruppe",
    "institute": "institute institut instituto istituto inst",
    "center": "center centre centro zentrum centrum ctr",
    "research": "research recerca investigacion investigacio ricerca forschung recherche investigacao",
    "neuroscience": "neuroscience neurosciences neurociencies neurociencias neurociencia neuroc",
    "catalan": "catalan catala catalana cat",
    "applied": "applied aplicades aplicadas aplicada",
    "medical": "medical medico medica medicine medicina medizin medizinische med",
    "saint": "saint sant santa san st sainte santo sao",
    "general": "general generale",
    "biomedical": "biomedical biomedica biomedico biomedicas",
    "doctor": "doctor dr dra doktor",
    "polyclinic": "polyclinic policlinica policlinico poliklinik poliklinika polyclinique",
}.items():
    for word in variants.split():
        _CANON[word] = canonical

_STOP = frozenset(
    "de del la las los el l d i y e et and of the di du des der die das le les van von da do dos al au en in at "
    "for on a".split())

# Legal forms and registry tags: never part of an institution's identity ("Bradenton Research Center, Inc.").
_DROP = frozenset(
    "inc incorporated llc ltd limited corp corporation co plc pllc pc gmbh ag bv nv sa sl slu sas sarl spa srl "
    "ab oy as asa kk pty lp llp parent".split())

# US state abbreviations used in site names ("The Cognitive Research Center of NJ"), US only.
_US_STATES = {
    "al": "alabama", "az": "arizona", "ca": "california", "co": "colorado", "ct": "connecticut", "fl": "florida",
    "ga": "georgia", "il": "illinois", "md": "maryland", "ma": "massachusetts", "mi": "michigan",
    "mn": "minnesota", "nj": "new jersey", "ny": "new york", "nyc": "new york", "nc": "north carolina",
    "oh": "ohio", "pa": "pennsylvania", "sc": "south carolina", "tn": "tennessee", "tx": "texas", "wa": "washington",
}
# Region names: a name whose words, once its city is removed, are only generic or region words
# ("University of California, Los Angeles", "New York University") keeps its city words —
# otherwise different institutions could collapse to one key ("university california").
REGION_WORDS = frozenset(
    "alabama arizona california colorado connecticut florida georgia illinois maryland massachusetts michigan "
    "minnesota jersey york carolina ohio pennsylvania tennessee texas washington state new north south east west"
    .split())  # not "provincial"/"national": those describe an institution, not where it is

# Words that make a segment a department/unit/faculty rather than the organisation.
DEPARTMENT_WORDS = frozenset(
    "department departament departamento dept servicio service servei unit unidad unitat division ward "
    "neurology neurologia neurologie psychiatry psiquiatria memory geriatrics geriatria oncology oncologia "
    "section seccion laboratory lab faculty facultad facultat faculdade facolta school escuela escola "
    "psychology psicologia physiotherapy fisioterapia nursing enfermeria pharmacy farmacia".split())

# Generic words that only DESCRIBE a speciality, as opposed to naming a kind of institution.
# Two names whose specific words are identical and that differ only by these are one institution
# ("Fundación CITA" / "Fundación CITA Alzheimer"). Institution-type words (hospital, clinic, …)
# are deliberately excluded: "Hospital San Juan" and "Clínica San Juan" can be different places.
DESCRIPTIVE_WORDS = frozenset(
    "alzheimer dementia memory neurology neuroscience oncology cancer cardiology psychiatry pediatric children "
    "research brain applied biomedical".split())

# Words that never distinguish one institution from another (used by layer 2).
GENERIC_WORDS = frozenset(
    "hospital clinic university institute center research foundation medical general health healthcare care "
    "service services science sciences clinical trial trials group network private public national regional "
    "biomedical neuroscience applied saint memory alzheimer dementia neurology oncology cancer cardiology "
    "psychiatry pediatric children diseases disease unit department".split()) | DEPARTMENT_WORDS

_STREET = re.compile(r"\b(?:gran\s+)?(calle|carrer|c|via|avenida|avinguda|avda|av|rua|strasse|street|road|"
                     r"avenue|ave|boulevard|blvd|plaza|placa|pza|paseo|passeig|pg|pso)\b\.?\s")
_SITE_NUMBERS = (
    re.compile(r"\(\s*site\s*(?:#|no\.?|number)?\s*[\w-]*\d[\w-]*\s*\)"),   # "( Site 1204)"
    re.compile(r"/\s*id\s*#?\s*\d+"),                                       # "/ID# 152643"
    re.compile(r"\bid\s*#\s*\d+"),
    re.compile(r"\bsite\s*(?:#|no\.?|number)?\s*\d+\b"),                    # "Site 6003"
    re.compile(r"#\s*\d+"),                                                # "… Salamanca #656"
)
_TRAILING_SITE = re.compile(r"\b(?:(?:clinical|investigational|investigative|research|study|trial)\s+)?site\s*$")
_SEGMENTS = re.compile(r"\s*(?:;|\s[-–]\s|\(|\)|,|/)\s*")
_ADDRESS_LEFTOVER = frozenset({"bis", "sn", "s", "n", "no", "num"})
_TOKEN = re.compile(r"[^0-9a-z]+")


@dataclass(frozen=True, slots=True)
class SiteNameKey:
    tokens: tuple[str, ...]   # sorted, unique, canonical
    key: str                  # " ".join(tokens) — the value hashed into the site ID


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().replace("&", " and ")


def _singular(word: str) -> str:
    """Light singularisation for matching only ("adults" → "adult"); short words and -ss/-us/-is stay."""
    if len(word) > 4 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _tokens(segment: str, *, us: bool = False) -> list[str]:
    out = []
    for raw in _TOKEN.split(segment):
        if not raw or raw in _DROP or (len(raw) == 1 and raw.isalpha()):
            continue
        if us and raw in _US_STATES:
            out.extend(_US_STATES[raw].split())
            continue
        word = _CANON.get(raw, raw)
        word = _CANON.get(_singular(word), _singular(word)) if not word.isdigit() else word
        if word not in _STOP:
            out.append(word)
    return out


_REGION_FORMS = REGION_WORDS | {_singular(w) for w in REGION_WORDS}  # "texas" is tokenised as "texa"
_BRACKETED_ACRONYM = re.compile(r"\(\s*[a-z]{2,6}\s*\)")  # "(UCSF)", "(ADRC)" — repeats of the name


def site_name_key(facility: str, city: str | None = None, country_iso: str | None = None) -> SiteNameKey:
    us = (country_iso or "").upper() == "US"
    text = _fold(facility)
    for pattern in _SITE_NUMBERS:
        text = pattern.sub(" ", text)
    text = _BRACKETED_ACRONYM.sub(" ", text)
    text = _TRAILING_SITE.sub(" ", text.strip())

    city_tokens = set(_tokens(_fold(city), us=us)) if city else set()
    for alias in city_aliases_of(city):
        city_tokens |= set(_tokens(_fold(alias), us=us))
    kept: list[str] = []
    for segment in _SEGMENTS.split(text):
        if not segment.strip():
            continue
        street = _STREET.search(segment)
        if street:  # "…Neurociencias-Gran via de Carles III": keep what precedes the street
            segment = segment[: street.start()]
        words = _tokens(segment, us=us)
        if not words or all(w.isdigit() or w in _ADDRESS_LEFTOVER for w in words):
            continue  # empty, or an address remnant such as "85 bis"
        if DEPARTMENT_WORDS & set(words) and set(words) <= (GENERIC_WORDS | city_tokens):
            continue  # a department / unit, not the organisation
        kept.extend(words)

    # postcodes and street numbers (4+ digits) never identify an institution; "12 de Octubre" keeps its 12
    kept = [t for t in kept if not (t.isdigit() and len(t) >= 4)]
    without_city = [t for t in kept if t not in city_tokens]
    if without_city and set(without_city) <= (GENERIC_WORDS | _REGION_FORMS):
        without_city = kept  # the city IS the identity ("New York University", "UC Los Angeles"): keep it
    tokens = without_city or kept or _tokens(text, us=us)
    unique = tuple(sorted(set(tokens)))
    return SiteNameKey(tokens=unique, key=" ".join(unique) or _fold(facility).strip())


_DISPLAY_SITE_NUMBER = re.compile(r"\s*(?:\(\s*site\s*[^)]*\)|/\s*id\s*#?\s*\d+|#\s*\d+)\s*", re.IGNORECASE)


def clean_display_name(raw: str) -> str:
    """
    Human-facing site name: the organisation part only, without sponsor site numbers
    or an appended department ("Hospital Mutua De Terrasa; Servicio de Neurologia"
    → "Hospital Mutua De Terrasa"). Never used for matching — only for display.
    """
    text = _DISPLAY_SITE_NUMBER.sub(" ", raw)
    head = text.split(";", 1)[0]
    return " ".join(head.split()).strip(" ,-–/") or " ".join(raw.split())


@lru_cache(maxsize=65536)
def city_words(city: str | None, country_iso: str | None = None) -> frozenset[str]:
    """The words a city (and its known aliases) contributes to site names in that city."""
    if not city:
        return frozenset()
    us = (country_iso or "").upper() == "US"
    words = set(_tokens(_fold(city), us=us))
    for alias in city_aliases_of(city):
        words |= set(_tokens(_fold(alias), us=us))
    return frozenset(words)

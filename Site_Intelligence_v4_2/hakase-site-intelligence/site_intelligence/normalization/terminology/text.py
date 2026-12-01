"""
Deterministic text normaliser for terminology matching.

The SAME function builds index keys and query keys, so the rules only need
to be *consistent*, not linguistically perfect (e.g. "diabetes" → "diabete"
on both sides still matches). Changing any rule changes the keys, so bump
``NORMALIZER_VERSION`` — saved indexes built with another version are
rejected at load time and must be rebuilt.

Steps
-----
1. Unicode NFKC, unify apostrophes, drop possessive "'s"
2. Strip accents (é → e), case-fold
3. Non-alphanumerics → spaces (hyphens, commas, brackets, slashes)
4. British → American spelling (tumour → tumor, haem… → hem…, oesophag… → esophag…)
5. Roman numerals after type/stage/grade/class/phase → digits (type ii → type 2)
6. Light singularisation of tokens longer than 4 characters (neoplasms → neoplasm)
"""
from __future__ import annotations

import re
import unicodedata

NORMALIZER_VERSION = "1"

_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "`": "'", "´": "'"})
_POSSESSIVE = re.compile(r"'s\b")
_NON_ALNUM = re.compile(r"[^0-9a-z]+")

# Whole-token replacements.
_SPELLING_TOKENS: dict[str, str] = {
    "tumour": "tumor",
    "tumours": "tumors",
    "tumoural": "tumoral",
    "fibre": "fiber",
    "fibres": "fibers",
    "behaviour": "behavior",
    "behavioural": "behavioral",
}

# Prefix replacements (longest first so "haemo" wins over "haem").
_SPELLING_PREFIXES: tuple[tuple[str, str], ...] = tuple(
    sorted(
        {
            "haemo": "hemo",
            "haema": "hema",
            "haem": "hem",
            "anaem": "anem",
            "leukaem": "leukem",
            "septicaem": "septicem",
            "ischaem": "ischem",
            "oesophag": "esophag",
            "oedem": "edem",
            "oestr": "estr",
            "paediatr": "pediatr",
            "gynaecolog": "gynecolog",
            "orthopaed": "orthoped",
            "foet": "fet",
            "coeliac": "celiac",
            "diarrhoe": "diarrhe",
            "dyspnoe": "dyspne",
            "glycaem": "glycem",
            "hypoglycaem": "hypoglycem",
            "hyperglycaem": "hyperglycem",
            "lipaem": "lipem",
            "uraem": "urem",
        }.items(),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)

_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}
_ROMAN_CONTEXT = frozenset({"type", "stage", "grade", "class", "phase"})
_SINGULAR_KEEP_SUFFIXES = ("ss", "us", "is")


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _american(token: str) -> str:
    if token in _SPELLING_TOKENS:
        return _SPELLING_TOKENS[token]
    for british, american in _SPELLING_PREFIXES:
        if token.startswith(british):
            return american + token[len(british):]
    return token


def _singular(token: str) -> str:
    if len(token) > 4 and token.endswith("s") and not token.endswith(_SINGULAR_KEEP_SUFFIXES):
        return token[:-1]
    return token


def tokens(text: str) -> list[str]:
    """Normalised tokens of ``text`` (see module docstring for the rules)."""
    cleaned = unicodedata.normalize("NFKC", text).translate(_APOSTROPHES)
    cleaned = _strip_accents(cleaned).casefold()
    cleaned = _POSSESSIVE.sub("", cleaned).replace("'", "")
    raw_tokens = [t for t in _NON_ALNUM.split(cleaned) if t]

    out: list[str] = []
    for token in raw_tokens:
        token = _american(token)
        if out and out[-1] in _ROMAN_CONTEXT and token in _ROMAN:
            token = _ROMAN[token]
        out.append(_singular(token))
    return out


def normalize(text: str) -> str:
    """Single matching key for a phrase."""
    return " ".join(tokens(text))


def inverted_variant(term: str) -> str | None:
    """
    MeSH names are often inverted: "Carcinoma, Non-Small-Cell Lung".
    Return the natural-order variant ("Non-Small-Cell Lung Carcinoma") for
    terms with exactly one comma, else None.
    """
    if term.count(",") != 1:
        return None
    head, tail = (part.strip() for part in term.split(","))
    if not head or not tail:
        return None
    return f"{tail} {head}"

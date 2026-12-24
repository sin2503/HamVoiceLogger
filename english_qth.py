"""Match HamQTH English QTH text to a Japanese municipality.

The English names come from the bundled JCC/JCG list. Coordinates come from
``data/municipalities.csv``. A prefecture name alone is left unmatched.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from jcc_jcg import iter_entries
from municipalities import Municipality, find_municipality, match_place_text

_JCC_PATH = Path(__file__).resolve().parent / "data" / "jcc_jcg.csv"

_KIND_BY_SUFFIX = {
    "gun": "gun",
    "shi": "city",
    "ku": "ku",
    "machi": "town",
    "cho": "town",
    "mura": "town",
    "son": "town",
    "city": "city",
    "ward": "ku",
    "town": "town",
    "village": "town",
    "county": "gun",
    "district": "ku",
}
_PREF_SUFFIX = {"ken", "to", "fu", "do", "pref", "prefecture"}
_MODIFIER_KIND = {
    "city": "city",
    "shi": "city",
    "ward": "ku",
    "ku": "ku",
    "town": "town",
    "machi": "town",
    "cho": "town",
    "village": "town",
    "mura": "town",
    "son": "town",
    "county": "gun",
    "gun": "gun",
    "district": "ku",
}
_PREF_WORDS = {"pref", "prefecture", "ken", "fu", "do"}
_ALIASES = {"atusgi": "atsugi", "tsuduki": "tsuzuki"}
_SKIP_WORDS = {"japan", "nihon"}
_GLUED_SUFFIXES = (
    "prefecture",
    "village",
    "county",
    "district",
    "city",
    "ward",
    "town",
    "pref",
    "machi",
    "mura",
    "shi",
    "cho",
    "son",
    "ken",
    "gun",
    "ku",
    "fu",
)
_GRID = re.compile(r"^[a-r]{2}[0-9]{2}([a-x]{2})?$")
_DIGITS = re.compile(r"^[0-9]+$")


@dataclass(frozen=True)
class _EnglishPlace:
    pref_key: str
    name_key: str
    kind: str
    parent_key: str
    place: Municipality


@dataclass(frozen=True)
class _Token:
    stem: str
    kind: str


def _english_key(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").strip().lower()
    text = re.sub(r"\([^)]*\)", "", text)
    return re.sub(r"[^a-z0-9]", "", text)


def _english_part(value: str) -> str:
    text = (value or "").strip()
    if " / " in text:
        return text.split(" / ", 1)[0].strip()
    return text


def _prefecture_name(pref: str) -> str:
    text = pref.strip()
    if text in {"北海道", "東京都", "大阪府", "京都府"}:
        return text
    if text == "東京":
        return "東京都"
    if text == "大阪":
        return "大阪府"
    if text == "京都":
        return "京都府"
    if text and not text.endswith(("都", "道", "府", "県")):
        return f"{text}県"
    return text


def _municipality_for_entry(pref: str, qth: str, name_ja: str, kind: str) -> Municipality | None:
    pref = _prefecture_name(pref)
    rest = qth
    if qth.startswith(pref):
        rest = qth[len(pref) :]
    elif pref.endswith("県") and qth.startswith(pref[:-1]):
        rest = qth[len(pref) - 1 :]
    elif pref in {"東京都", "大阪府", "京都府"} and qth.startswith(pref[:-1]):
        rest = qth[len(pref) - 1 :]
    found = match_place_text(f"{pref}{rest}" if rest else pref)
    if found is not None:
        return found
    found = match_place_text(qth)
    if found is not None:
        return found
    if kind != "Gun":
        return find_municipality(pref, rest) if rest else None
    for suffix in ("町", "村", "市"):
        found = find_municipality(pref, f"{name_ja}{suffix}")
        if found is not None:
            return found
    return None


@lru_cache(maxsize=1)
def _catalog() -> tuple[_EnglishPlace, ...]:
    if not _JCC_PATH.is_file():
        return ()
    english_by_code: dict[str, str] = {}
    pref_key_by_code: dict[str, str] = {}
    with _JCC_PATH.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            code = (row.get("CNTY") or "").strip()
            if not code:
                continue
            english_by_code[code] = _english_key(_english_part(row.get("CNTY Name") or ""))
            pref_key_by_code[code] = _english_key(_english_part(row.get("STATE Name") or ""))
    places: list[_EnglishPlace] = []
    for entry in iter_entries():
        if entry.deleted:
            continue
        municipality = _municipality_for_entry(
            entry.pref_ja, entry.qth, entry.name_ja, entry.kind
        )
        if municipality is None:
            continue
        name_key = english_by_code.get(entry.code, "")
        pref_key = pref_key_by_code.get(entry.code, "")
        if len(name_key) < 2 or not pref_key:
            continue
        kind = "city"
        parent_key = ""
        if entry.kind == "Gun":
            kind = "gun"
        elif entry.kind == "Ku" or (
            len(entry.code) == 6 and entry.code.startswith("1001")
        ):
            kind = "ku"
            if not entry.code.startswith("1001"):
                parent_key = english_by_code.get(entry.code[:4], "")
        places.append(
            _EnglishPlace(pref_key, name_key, kind, parent_key, municipality)
        )
    return tuple(places)


@lru_cache(maxsize=1)
def _places_by_name() -> dict[str, tuple[_EnglishPlace, ...]]:
    grouped: dict[str, list[_EnglishPlace]] = {}
    for place in _catalog():
        grouped.setdefault(place.name_key, []).append(place)
    return {key: tuple(rows) for key, rows in grouped.items()}


@lru_cache(maxsize=1)
def _prefecture_keys() -> frozenset[str]:
    return frozenset(place.pref_key for place in _catalog())


@lru_cache(maxsize=1)
def _place_keys() -> frozenset[str]:
    return frozenset(place.name_key for place in _catalog())


def match_english_qth(text: str) -> Municipality | None:
    """Return one municipality when the English QTH names a single place."""
    tokens = _tokens(text)
    if not tokens:
        return None
    pref_stems: list[str] = []
    places: list[_Token] = []
    prefectures = _prefecture_keys()
    for token in tokens:
        named_place = token.kind in {"gun", "city", "ku", "town"}
        prefecture = token.stem in prefectures and (
            token.kind == "" or token.kind == "pref"
        )
        if prefecture and not named_place:
            pref_stems.append(token.stem)
            continue
        places.append(token)
    if not places:
        return None
    pref = pref_stems[0] if len(set(pref_stems)) == 1 else ""
    stems = {token.stem for token in places}
    hits: list[_EnglishPlace] = []
    by_name = _places_by_name()
    for token in places:
        for place in by_name.get(token.stem, ()):
            if pref and place.pref_key != pref:
                continue
            if not _kind_matches(token.kind, place.kind):
                continue
            if place not in hits:
                hits.append(place)
    with_parent = [
        place
        for place in hits
        if place.parent_key and place.parent_key in stems
    ]
    chosen = with_parent or hits
    unique = {(place.place.pref, place.place.name): place.place for place in chosen}
    if len(unique) == 1:
        return next(iter(unique.values()))
    return None


def _kind_matches(token_kind: str, place_kind: str) -> bool:
    if token_kind in {"", "town"}:
        return True
    return token_kind == place_kind


def _tokens(qth: str) -> list[_Token]:
    normalized = unicodedata.normalize("NFKC", qth or "").lower()
    normalized = re.sub(r"[^a-z0-9\-\s]", " ", normalized)
    tokens: list[_Token] = []
    for word in normalized.split():
        token = _token(word)
        if token is not None:
            tokens.append(token)
    folded: list[_Token] = []
    for token in tokens:
        if token.kind == "" and token.stem in _PREF_WORDS and folded:
            previous = folded.pop()
            if previous.kind == "":
                folded.append(_Token(previous.stem, "pref"))
                continue
            folded.append(previous)
            continue
        modifier = _MODIFIER_KIND.get(token.stem)
        if token.kind == "" and modifier is not None and folded:
            previous = folded.pop()
            if previous.kind == "":
                folded.append(_Token(previous.stem, modifier))
                continue
            folded.append(previous)
            continue
        folded.append(token)
    return folded


def _token(word: str) -> _Token | None:
    clean = re.sub(r"[^a-z0-9\-]", "", word)
    if not clean:
        return None
    parts = [part for part in clean.split("-") if part]
    stem = ""
    kind = ""
    if len(parts) >= 2 and parts[-1] in _KIND_BY_SUFFIX:
        stem = "".join(parts[:-1])
        kind = _KIND_BY_SUFFIX[parts[-1]]
    elif len(parts) >= 2 and parts[-1] in _PREF_SUFFIX:
        stem = "".join(parts[:-1])
        kind = "pref"
    else:
        stem = "".join(parts)
        if stem not in _place_keys() and stem not in _prefecture_keys():
            stem, kind = _split_glued_suffix(stem)
    if _DIGITS.fullmatch(stem) or _GRID.fullmatch(stem) or len(stem) < 2:
        return None
    stem = _ALIASES.get(stem, stem)
    if stem in _SKIP_WORDS:
        return None
    if kind == "":
        for suffix in ("prefecture", "pref", "ken", "fu", "do"):
            if not stem.endswith(suffix) or len(stem) <= len(suffix) + 1:
                continue
            head = stem[: -len(suffix)]
            if head in _prefecture_keys():
                stem = head
                kind = "pref"
                break
    return _Token(stem, kind)


def _split_glued_suffix(stem: str) -> tuple[str, str]:
    for suffix in _GLUED_SUFFIXES:
        if not stem.endswith(suffix) or len(stem) <= len(suffix) + 1:
            continue
        head = stem[: -len(suffix)]
        if suffix in _PREF_SUFFIX and head in _prefecture_keys():
            return head, "pref"
        if suffix in _KIND_BY_SUFFIX and head in _place_keys():
            return head, _KIND_BY_SUFFIX[suffix]
    return stem, ""

"""Loads the Universal Language Code Crosswalk and builds in-memory lookup indices.

See LANGUAGE_RESOLVER_BUILD_SPEC.md section 4 for the index definitions.
"""
from __future__ import annotations

import functools
from dataclasses import dataclass, field

import pandas as pd

# Columns that feed code_index (spec section 4, row 1). Deliberately excludes
# MARC Code, CLDR Code and ISO 639-5 -- the latter is family-only (family_index).
CODE_COLUMNS = [
    "ISO 639-3",
    "ISO 639-1",
    "ISO 639-2/B",
    "ISO 639-2/T",
    "BCP 47 Language Subtag",
    "Wikimedia Code",
    "Keyman/SIL Code",
    "LanguageTool Code",
    "Glottolog Code",
]

NAME_COLUMNS = ["Language Name", "Alternate Names", "Native Name"]

# Common short English words that collide with real ISO codes (spec section 4,
# last paragraph). Only 2-3 letter words matter since codes are 2-3 chars.
COMMON_ENGLISH_WORDS = {
    "a", "i", "am", "an", "as", "at", "be", "by", "do", "go", "he", "if",
    "in", "is", "it", "me", "my", "no", "of", "on", "or", "so", "to", "up",
    "us", "we", "all", "and", "any", "are", "but", "can", "day", "did",
    "for", "get", "had", "has", "her", "him", "his", "how", "its", "let",
    "man", "may", "new", "not", "now", "off", "old", "one", "our", "out",
    "own", "put", "run", "say", "see", "she", "the", "too", "two", "use",
    "was", "way", "who", "why", "yes", "yet", "you",
}


def _clean(value):
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    text = str(value).strip()
    return text if text else None


@dataclass
class CrosswalkIndex:
    rows_by_iso3: dict = field(default_factory=dict)
    family_rows: dict = field(default_factory=dict)
    code_index: dict = field(default_factory=dict)
    name_index: dict = field(default_factory=dict)
    deprecated_index: dict = field(default_factory=dict)
    family_index: dict = field(default_factory=dict)
    ambiguous_codes: set = field(default_factory=set)
    region_names: set = field(default_factory=set)
    script_index: dict = field(default_factory=dict)

    def get_row(self, iso3: str):
        return self.rows_by_iso3.get(iso3)

    def get_scripts(self, row: dict | None):
        """Looks up script info for a Crosswalk row via its BCP 47 subtag.
        Returns None if the row has no BCP 47 code or that code isn't in the
        Lang-Script tab (older Crosswalk files won't have that sheet at all,
        in which case script_index is just empty and this always returns
        None)."""
        if not row:
            return None
        bcp47 = row.get("BCP 47 Language Subtag")
        if not bcp47:
            return None
        return self.script_index.get(_normalize_code_key(bcp47))


def _normalize_code_key(value: str) -> str:
    return value.strip().lower()


def _normalize_name_key(value: str) -> str:
    return value.strip().lower()


def build_script_index(script_rows: list[dict]) -> dict:
    """Lang-Script tab -> BCP 47 code (lowercased) -> scripts info.

    Columns: BCP 47 Language Subtag, Language Name, Scripts Supported
    (comma-separated ISO 15924 codes, e.g. "Cyrl, Latn"), Primary Script.
    """
    index = {}
    for row in script_rows:
        code = row.get("BCP 47 Language Subtag")
        if not code:
            continue
        supported = row.get("Scripts Supported")
        scripts = [s.strip() for s in supported.split(",")] if supported else []
        index[_normalize_code_key(code)] = {
            "scripts_supported": scripts,
            "primary_script": row.get("Primary Script"),
        }
    return index


def build_index(rows: list[dict], script_rows: list[dict] | None = None) -> CrosswalkIndex:
    idx = CrosswalkIndex()
    if script_rows:
        idx.script_index = build_script_index(script_rows)

    live_rows = []
    deprecated_rows = []
    for row in rows:
        code_type = row.get("Code Type") or ""
        if "family" in code_type.lower():
            fam_code = row.get("ISO 639-5")
            fam_name = row.get("Language Name")
            if fam_code and fam_name:
                idx.family_index[_normalize_code_key(fam_code)] = fam_name
                idx.family_rows[_normalize_code_key(fam_code)] = row
            continue

        iso3 = row.get("ISO 639-3")
        if iso3:
            idx.rows_by_iso3[iso3] = row

        if row.get("Deprecated") == "Yes":
            deprecated_rows.append(row)
        else:
            live_rows.append(row)

    # code_index: only from live (non-deprecated) rows, so a retired code
    # routes through deprecated_index instead of resolving to the stale row.
    # Keyman/SIL Code and LanguageTool Code cells often list several
    # semicolon-separated variant codes in one cell (e.g. "ee-brai; ee-latn;
    # ee-zzzz") -- split them the same way Alternate Names is split, so each
    # individual variant code is independently look-up-able.
    for row in live_rows:
        iso3 = row.get("ISO 639-3")
        for col in CODE_COLUMNS:
            value = row.get(col)
            if not value:
                continue
            for token in str(value).split(";"):
                token = token.strip()
                if not token:
                    continue
                key = _normalize_code_key(token)
                idx.code_index.setdefault(key, iso3)

    # name_index: from every row (spec section 4 says keep all, including
    # rows that later turn out deprecated -- that is what produces genuine
    # multi-code name ambiguity, e.g. "Paranan" -> prf (current) / agp (retired)).
    for row in rows:
        code_type = row.get("Code Type") or ""
        if "family" in code_type.lower():
            continue
        iso3 = row.get("ISO 639-3")
        if not iso3:
            continue

        primary = row.get("Language Name")
        if primary:
            key = _normalize_name_key(primary)
            idx.name_index.setdefault(key, []).append({"iso3": iso3, "is_alternate": False})

        alt = row.get("Alternate Names")
        if alt:
            for name in str(alt).split(";"):
                name = name.strip()
                if not name:
                    continue
                key = _normalize_name_key(name)
                idx.name_index.setdefault(key, []).append({"iso3": iso3, "is_alternate": True})

        native = row.get("Native Name")
        if native:
            key = _normalize_name_key(native)
            idx.name_index.setdefault(key, []).append({"iso3": iso3, "is_alternate": True})

    # deprecated_index: old code -> current code, only when Replaced By names
    # a code that actually exists as a live row (a bare "split into multiple
    # codes" with no single successor can't be auto-resolved).
    for row in deprecated_rows:
        old_code = row.get("ISO 639-3")
        replaced_by = row.get("Replaced By")
        if not old_code or not replaced_by:
            continue
        replaced_by = replaced_by.strip()
        if replaced_by in idx.rows_by_iso3:
            idx.deprecated_index[_normalize_code_key(old_code)] = {
                "current_code": replaced_by,
                "reason": row.get("Deprecated Reason"),
                "old_row": row,
            }

    # ambiguous/stopword-ish codes: any code (from any column, live rows)
    # that is also a common short English word.
    for key in idx.code_index:
        if key in COMMON_ENGLISH_WORDS and 2 <= len(key) <= 3:
            idx.ambiguous_codes.add(key)

    from language_resolver.matching import extract_region_names
    idx.region_names = extract_region_names(rows)

    return idx


def _load_sheet_rows(xlsx_path: str, sheet_name: str) -> list[dict]:
    df = pd.read_excel(xlsx_path, sheet_name=sheet_name)
    rows = []
    for record in df.to_dict(orient="records"):
        rows.append({col: _clean(val) for col, val in record.items()})
    return rows


def load_rows(xlsx_path: str) -> list[dict]:
    return _load_sheet_rows(xlsx_path, "Crosswalk")


def load_script_rows(xlsx_path: str) -> list[dict]:
    """Reads the Lang-Script tab if the file has one; returns [] otherwise
    so older Crosswalk files without that sheet still load fine."""
    try:
        return _load_sheet_rows(xlsx_path, "Lang-Script")
    except ValueError:
        return []


def load_index(xlsx_path: str) -> CrosswalkIndex:
    return build_index(load_rows(xlsx_path), load_script_rows(xlsx_path))


@functools.lru_cache(maxsize=8)
def cached_index(xlsx_path: str) -> CrosswalkIndex:
    """Cached by path so repeated resolve() calls in one process don't re-read the file."""
    return load_index(xlsx_path)

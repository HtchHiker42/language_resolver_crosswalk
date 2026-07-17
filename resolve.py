"""Public entry point: resolve(input) -> list of match dicts.

Auto-detects structured (dict) vs unstructured (str) input per
LANGUAGE_RESOLVER_BUILD_SPEC.md section 3, and dispatches to matching.py.
"""
from __future__ import annotations

import os

from language_resolver import matching
from language_resolver.crosswalk_index import cached_index

DEFAULT_CROSSWALK_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "Universal_Language_Code_Crosswalk_v1.2_AUDITED.xlsx",
)


def get_index(crosswalk_path: str | None = None):
    path = crosswalk_path or DEFAULT_CROSSWALK_PATH
    return cached_index(path)


def resolve(data, index=None, crosswalk_path: str | None = None) -> list[dict]:
    """Resolve a structured dict/JSON object or a plain text string into a
    ranked list of language candidates. See spec section 6 for the output
    schema."""
    idx = index or get_index(crosswalk_path)

    if isinstance(data, dict):
        raw_matches = matching.match_structured(data, idx)
    elif isinstance(data, str):
        raw_matches = matching.match_unstructured(data, idx)
    else:
        raise TypeError(f"resolve() expects a dict or str, got {type(data).__name__}")

    return matching.finalize_matches(raw_matches, idx)

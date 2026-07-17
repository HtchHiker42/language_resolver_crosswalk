"""Matching logic: structured field lookup, unstructured text scanning,
confidence scoring, context boosts and ambiguity handling.

See LANGUAGE_RESOLVER_BUILD_SPEC.md section 5 for the rules this implements.
"""
from __future__ import annotations

import re

from rapidfuzz import fuzz, process

from language_resolver.crosswalk_index import COMMON_ENGLISH_WORDS

# --- Tunables -----------------------------------------------------------
# Spec section 5 gives these as starting points, not gospel (see README /
# task summary for what got tuned and why).
FUZZY_THRESHOLD = 85         # rapidfuzz score_cutoff
FUZZY_CONFIDENCE_CAP = 75    # fuzzy matches never outrank a clean exact match
CONFIDENCE_FLOOR = 40        # below this, omit rather than force a guess
CONTEXT_BOOST_POINTS = 10    # flat boost when any trigger fires, capped combined
MAX_CONFIDENCE = 99          # never claim absolute certainty
MIN_FUZZY_NGRAM_LEN = 5      # don't fuzzy-match tokens shorter than this (below
                              # this, ordinary short English words like "were"
                              # or "near" collide with tiny crosswalk names by
                              # pure edit-distance chance -- see task summary)
MIN_FUZZY_TARGET_LEN = 5     # don't fuzzy-match against tiny crosswalk names

STRUCTURED_FIELD_NAMES = {
    "language", "lang", "langcode", "languagecode", "locale", "iso",
    "isocode", "iso6393", "iso6391", "bcp47", "wikimediacode",
    "glottolog", "glottocode",
}

CODE_CONTEXT_WORDS = {"code", "language", "lang", "iso", "locale"}
CONTEXT_BOOST_WORDS = {
    "language", "speakers", "dialect", "translation", "locale", "fluent", "native",
}

TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
REGION_RE = re.compile(r"\(([A-Z][a-zA-Z]*(?:\s[A-Z][a-zA-Z]*){0,2})\)")

# Trailing possessive clitics ("Igbo's", "speakers'") aren't part of the
# language name itself -- strip them so the remaining token can still hit
# name_index/code_index. Checked longer suffixes first so "'s" doesn't leave
# a stray apostrophe behind. Curly '’' shows up in real Crosswalk cells
# (e.g. "Alaba-K’abeena") so both quote styles are handled, but only when
# they trail the token -- an apostrophe *inside* a name (like that example)
# must survive untouched.
_POSSESSIVE_SUFFIXES = ("'s", "’s", "'", "’")


def _strip_trailing_possessive(word: str) -> tuple[str, int]:
    for suffix in _POSSESSIVE_SUFFIXES:
        if len(word) > len(suffix) and word.endswith(suffix):
            return word[: -len(suffix)], len(suffix)
    return word, 0


def normalize_field_name(key: str) -> str:
    return re.sub(r"[-_\s]", "", key.strip().lower())


def extract_region_names(rows: list[dict]) -> set:
    """Country/region names pulled from the Crosswalk's own Notes column
    (spec 5.2.5: "a recognized country/region name from the crosswalk's Notes")."""
    names = set()
    for row in rows:
        notes = row.get("Notes")
        if not notes:
            continue
        for m in REGION_RE.finditer(notes):
            names.add(m.group(1).lower())
    return names


def tokenize(text: str):
    tokens = []
    for m in TOKEN_RE.finditer(text):
        word, cut = _strip_trailing_possessive(m.group(0))
        tokens.append((word, m.start(), m.end() - cut))
    return tokens


def build_ngrams(tokens, max_n=4):
    ngrams = []
    n_tokens = len(tokens)
    for n in range(1, max_n + 1):
        for i in range(0, n_tokens - n + 1):
            chunk = tokens[i:i + n]
            text = " ".join(t[0] for t in chunk)
            ngrams.append({
                "text": text,
                "start": chunk[0][1],
                "end": chunk[-1][2],
                "n": n,
                "token_idx": i,
            })
    return ngrams


def has_context_boost(full_text: str, region_names: set) -> bool:
    lowered = full_text.lower()
    words = set(re.findall(r"[a-z']+", lowered))
    if words & CONTEXT_BOOST_WORDS:
        return True
    for region in region_names:
        if re.search(r"\b" + re.escape(region) + r"\b", lowered):
            return True
    return False


def _is_code_dense(tokens, index) -> bool:
    if not tokens or len(tokens) > 6:
        return False
    hits = sum(1 for t in tokens if t[0].lower() in index.code_index)
    return hits / len(tokens) >= 0.5


def _has_bracket_context(ng, full_text) -> bool:
    start, end = ng["start"], ng["end"]
    before_text = full_text[:start].rstrip(" :")
    after_text = full_text[end:].lstrip(" :")
    if before_text.endswith("(") or before_text.endswith("["):
        return True
    if after_text.startswith(")") or after_text.startswith("]"):
        return True
    return False


def _has_code_context(ng, tokens, full_text, code_dense, consumed=frozenset(), key=None) -> bool:
    if code_dense:
        return True
    if _has_bracket_context(ng, full_text):
        return True

    # A common English word that also happens to be a code (as, an, no, ...)
    # needs the stronger bracket/code-dense signal above -- mere adjacency to
    # a trigger word is too easy to trip by accident (e.g. "...Sign Language
    # for deaf students": "for" [the code] sits right after "Language", but
    # that "Language" belongs to an unrelated already-matched name).
    if key is not None and key in COMMON_ENGLISH_WORDS:
        return False

    words = [t[0].lower() for t in tokens]
    i = ng["token_idx"]
    before_idx, after_idx = i - 1, i + 1
    before = words[before_idx] if before_idx >= 0 and before_idx not in consumed else None
    after = words[after_idx] if after_idx < len(words) and after_idx not in consumed else None
    return before in CODE_CONTEXT_WORDS or after in CODE_CONTEXT_WORDS


def match_structured(data: dict, index) -> list[dict]:
    raw_matches = []
    found_known_field = False
    handled_keys = set()

    for key, value in data.items():
        if not isinstance(value, str) or not value.strip():
            continue
        norm_key = normalize_field_name(key)
        if norm_key not in STRUCTURED_FIELD_NAMES:
            continue
        found_known_field = True
        handled_keys.add(key)
        raw_matches.extend(_match_structured_value(value, norm_key, index))

    # long free-text fields get the unstructured pipeline in addition to any
    # structured fields found (spec section 3).
    for key, value in data.items():
        if key in handled_keys or not isinstance(value, str):
            continue
        if _looks_like_long_freetext(value):
            raw_matches.extend(match_unstructured(value, index))

    if not found_known_field:
        for key, value in data.items():
            if key in handled_keys or not isinstance(value, str) or not value.strip():
                continue
            if _looks_like_long_freetext(value):
                continue  # already covered above
            raw_matches.extend(match_unstructured(value, index))

    return raw_matches


def _looks_like_long_freetext(value: str) -> bool:
    return len(value.strip()) > 30 or len(value.split()) > 4


def _match_structured_value(value: str, norm_key: str, index) -> list[dict]:
    raw = value.strip()
    candidates = [raw]
    if norm_key in {"locale", "bcp47"} and re.search(r"[-_]", raw):
        candidates.append(re.split(r"[-_]", raw)[0])

    for candidate in candidates:
        key = candidate.lower()
        if key in index.code_index:
            iso3 = index.code_index[key]
            return [{
                "iso3": iso3,
                "matched_text": value,
                "base_confidence": 95,
                "method": "structured_exact_code",
                "notes": "",
            }]

    code_shaped = bool(re.fullmatch(r"[A-Za-z0-9]{2,8}", raw))
    if code_shaped:
        dep = index.deprecated_index.get(raw.lower())
        if dep:
            return [{
                "iso3": dep["current_code"],
                "matched_text": value,
                "base_confidence": 80,
                "method": "structured_deprecated_code",
                "notes": (
                    f"'{raw}' is a deprecated code"
                    + (f" ({dep['reason']})" if dep["reason"] else "")
                    + f"; resolved to current code '{dep['current_code']}'."
                ),
            }]

    # No match at all: fall through to the unstructured pipeline on this
    # value, capped 10 points below what unstructured alone would give.
    sub_matches = match_unstructured(value, index)
    for m in sub_matches:
        m["base_confidence"] = max(0, m["base_confidence"] - 10)
        m["method"] = f"structured_fallback_{m['method']}"
    return sub_matches


def match_unstructured(text: str, index) -> list[dict]:
    region_names = getattr(index, "region_names", set())
    tokens = tokenize(text)
    if not tokens:
        return []
    ngrams = build_ngrams(tokens)
    code_dense = _is_code_dense(tokens, index)

    raw_matches = []
    consumed = set()

    # 1. exact name match, longest n-grams first so multi-word names win
    for ng in sorted(ngrams, key=lambda x: -x["n"]):
        idx_range = set(range(ng["token_idx"], ng["token_idx"] + ng["n"]))
        if idx_range & consumed:
            continue
        key = ng["text"].lower()
        entries = index.name_index.get(key)
        if not entries:
            continue
        # a "name" that's also a common English word (e.g. the crosswalk's
        # real entries "As" [asz], "To" [toz], "The" [thx]) needs the same
        # code-like context as a bare code, or ordinary prose false-positives.
        if key in COMMON_ENGLISH_WORDS:
            if key in index.code_index:
                # same short string is also a real code (e.g. "as" -> Assamese
                # via ISO 639-1): the code interpretation is the standard one,
                # so defer entirely to the exact-code-match phase below.
                continue
            if not _has_code_context(ng, tokens, text, code_dense, consumed, key):
                continue
        consumed |= idx_range
        for e in entries:
            base = 85 if e["is_alternate"] else 90
            raw_matches.append({
                "iso3": e["iso3"],
                "matched_text": ng["text"],
                "base_confidence": base,
                "method": "exact_name_match",
                "span": (ng["start"], ng["end"]),
                "notes": "",
            })

    # 2. exact code match (context-gated), single tokens only
    for ng in ngrams:
        if ng["n"] != 1:
            continue
        if ng["token_idx"] in consumed:
            continue
        key = ng["text"].lower()
        if key not in index.code_index:
            continue
        if not _has_code_context(ng, tokens, text, code_dense, consumed, key):
            continue
        consumed.add(ng["token_idx"])
        raw_matches.append({
            "iso3": index.code_index[key],
            "matched_text": ng["text"],
            "base_confidence": 85,
            "method": "exact_code_match",
            "span": (ng["start"], ng["end"]),
            "notes": "",
        })

    # 3. fuzzy name match for n-grams not already consumed
    fuzzy_targets = [k for k in index.name_index if len(k) >= MIN_FUZZY_TARGET_LEN]
    if fuzzy_targets:
        for ng in ngrams:
            idx_range = set(range(ng["token_idx"], ng["token_idx"] + ng["n"]))
            if idx_range & consumed:
                continue
            candidate_text = ng["text"].strip()
            if len(candidate_text) < MIN_FUZZY_NGRAM_LEN:
                continue
            key = candidate_text.lower()
            if key in index.name_index:
                continue  # would already be an exact match
            if key in CODE_CONTEXT_WORDS:
                continue  # a bare structural marker ("lang", "code", ...), not content
            # fuzz.ratio (plain edit-distance) rather than WRatio: WRatio's
            # partial-ratio component treats a short crosswalk name that's a
            # literal substring of the candidate as a ~perfect match (e.g.
            # "community" contains "munit" -> WRatio 90), which is useless
            # noise here. Plain ratio only rewards true near-misspellings.
            result = process.extractOne(
                key, fuzzy_targets, scorer=fuzz.ratio, score_cutoff=FUZZY_THRESHOLD
            )
            if not result:
                continue
            matched_key, score, _ = result
            confidence = min(FUZZY_CONFIDENCE_CAP, round(score) - 15)
            if confidence <= 0:
                continue
            consumed |= idx_range
            for e in index.name_index[matched_key]:
                raw_matches.append({
                    "iso3": e["iso3"],
                    "matched_text": ng["text"],
                    "base_confidence": confidence,
                    "method": "fuzzy_name_match",
                    "span": (ng["start"], ng["end"]),
                    "notes": f"Fuzzy matched against '{matched_key}' (similarity {round(score)}).",
                })

    # 4. context boost, applied uniformly to every match found in this text
    boost = CONTEXT_BOOST_POINTS if has_context_boost(text, region_names) else 0
    for m in raw_matches:
        m["base_confidence"] = min(MAX_CONFIDENCE, m["base_confidence"] + boost)

    return raw_matches


def finalize_matches(raw_matches: list[dict], index) -> list[dict]:
    """Applies dedupe (5.2.6), ambiguity grouping (5.3) and the confidence
    floor, then formats results per section 6."""
    # group by mention (matched_text, span) -- each mention-instance may
    # resolve to one code (simple) or several unrelated codes (ambiguous).
    mention_groups = {}
    for m in raw_matches:
        span = m.get("span")
        mention_key = (m["matched_text"].lower(), span)
        mention_groups.setdefault(mention_key, []).append(m)

    simple_by_code: dict[str, list[dict]] = {}
    ambiguous_entries = []

    for mention_key, matches in mention_groups.items():
        codes = {m["iso3"] for m in matches}
        if len(codes) > 1:
            # keep the best match per code within this mention
            best_per_code = {}
            for m in matches:
                cur = best_per_code.get(m["iso3"])
                if cur is None or m["base_confidence"] > cur["base_confidence"]:
                    best_per_code[m["iso3"]] = m
            ambiguous_entries.append((mention_key[0], list(best_per_code.values())))
        else:
            m = matches[0]
            for other in matches[1:]:
                if other["base_confidence"] > m["base_confidence"]:
                    m = other
            simple_by_code.setdefault(m["iso3"], []).append(m)

    results = []

    for iso3, matches in simple_by_code.items():
        best = max(matches, key=lambda m: m["base_confidence"])
        conf = round(best["base_confidence"])
        if conf < CONFIDENCE_FLOOR:
            continue
        results.append(_format_simple(best, conf, index))

    for matched_text, candidates in ambiguous_entries:
        surviving = [c for c in candidates if round(c["base_confidence"]) >= CONFIDENCE_FLOOR]
        if not surviving:
            continue
        if len(surviving) == 1:
            c = surviving[0]
            results.append(_format_simple(c, round(c["base_confidence"]), index))
            continue
        surviving.sort(key=lambda c: -c["base_confidence"])
        candidate_list = []
        note_names = []
        for c in surviving:
            row = index.get_row(c["iso3"])
            name = row.get("Language Name") if row else c["iso3"]
            deprecated = row.get("Deprecated") == "Yes" if row else False
            scripts = index.get_scripts(row)
            candidate_list.append({
                "iso_639_3": c["iso3"],
                "language_name": name,
                "confidence_pct": round(c["base_confidence"]),
                "scripts_supported": scripts["scripts_supported"] if scripts else None,
                "primary_script": scripts["primary_script"] if scripts else None,
            })
            note_names.append(f"{name} [{c['iso3']}]{' (deprecated)' if deprecated else ''}")
        results.append({
            "matched_text": matched_text,
            "iso_639_3": None,
            "candidates": candidate_list,
            "match_method": surviving[0]["method"],
            "notes": (
                f"Ambiguous — '{matched_text}' matches more than one entry in the crosswalk: "
                + ", ".join(note_names) + ". Text does not disambiguate which one."
            ),
        })

    results.sort(key=lambda r: -(r.get("confidence_pct") or max(
        c["confidence_pct"] for c in r.get("candidates", [{"confidence_pct": 0}])
    )))
    return results


def _format_simple(match: dict, confidence: int, index) -> dict:
    row = index.get_row(match["iso3"])
    code_type = row.get("Code Type") if row else None
    notes = match.get("notes", "")
    if row and code_type and "macrolanguage" in code_type.lower():
        members = row.get("Macrolanguage Members")
        member_count = len([m for m in members.split(";") if m.strip()]) if members else 0
        macro_note = (
            f"'{row.get('Language Name')}' is a macrolanguage covering {member_count} "
            "individual ISO 639-3 codes; text does not specify which variety."
        )
        notes = f"{notes} {macro_note}".strip()

    scripts = index.get_scripts(row)
    return {
        "matched_text": match["matched_text"],
        "iso_639_3": match["iso3"],
        "iso_639_1": row.get("ISO 639-1") if row else None,
        "language_name": row.get("Language Name") if row else None,
        "code_type": code_type,
        "confidence_pct": confidence,
        "match_method": match["method"],
        "notes": notes,
        "scripts_supported": scripts["scripts_supported"] if scripts else None,
        "primary_script": scripts["primary_script"] if scripts else None,
    }

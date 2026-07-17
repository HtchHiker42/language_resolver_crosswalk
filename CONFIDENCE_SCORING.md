# How confidence is scored

All of this lives in [`matching.py`](matching.py). Every match starts from a
**base confidence** tier determined by *how* it was found, then gets a
**context boost**, then gets clamped by a **floor** and a **ceiling**. There's
no machine learning here — it's a fixed rulebook, which is what makes each
score explainable.

## 1. Base confidence tiers

| Match method | Base confidence | Where |
|---|---|---|
| Structured field, exact code (`{"lang_code": "hau"}`) | **95** | `_match_structured_value`, `structured_exact_code` |
| Structured field, deprecated code resolved via `deprecated_index` | **80** | `_match_structured_value`, `structured_deprecated_code` |
| Structured field, value doesn't resolve at all | *(unstructured result on that value) − 10* | `_match_structured_value`, falls through to `match_unstructured` |
| Free text, exact match on a language's **primary** name | **90** | `match_unstructured` step 1, `exact_name_match` |
| Free text, exact match on an **alternate/native** name | **85** | same step, `entries[i]["is_alternate"]` |
| Free text, bare code token in code-like context (`(lang: as)`) | **85** | `match_unstructured` step 2, `exact_code_match` |
| Free text, fuzzy/misspelled name match | `round(similarity_score) − 15`, **capped at 75** | `match_unstructured` step 3, `fuzzy_name_match` |

The ordering (95 → 90/85 → 85 → ≤75) is deliberate: a field explicitly
labeled as a language code is the strongest signal, an exact name/code match
in free text is next, and a fuzzy guess is always weakest — the 75 cap
guarantees fuzzy can never outrank a clean exact match.

**Why a structured field that doesn't resolve gets a −10 penalty, not a flat
score:** a field the input author explicitly labeled `language` and got
wrong is a *weaker* signal than free text randomly happening to name a
language correctly — so whatever the unstructured pipeline would have scored
that same string gets docked 10 points on top.

## 2. Context boost (free text only)

After the base tiers are assigned, `match_unstructured` scans the *whole*
input text once (not per-match) for two kinds of supporting evidence:

- one of `{language, speakers, dialect, translation, locale, fluent, native}`
  appears anywhere as a whole word, or
- a country/region name appears that was scraped out of the Crosswalk's own
  `Notes` column (things like `(Nigeria)`, `(Tanzania)` that show up in
  "split into X (country) / Y (country)" deprecation notes) via `REGION_RE`.

If either is true, **every** match found in that text gets **+10**, applied
once (`CONTEXT_BOOST_POINTS`), not per trigger word — the spec caps the
combined boost at 10, so there was no reason to build per-word stacking.
This is a flat yes/no signal about the text as a whole, not a per-match
proximity score.

## 3. Ceiling and floor

- **Ceiling: 99.** Even a 90-base exact match plus a 10-point boost gets
  clamped to 99, never 100 — "never claim absolute certainty" (spec §5.2.5).
- **Floor: 40** (`CONFIDENCE_FLOOR`). Anything that ends up below 40 after
  all adjustments is dropped from the output entirely rather than shown as a
  low-confidence guess — same principle as the Crosswalk itself leaving weak
  cells blank instead of guessing.

## 4. Fuzzy matching specifics

`fuzz.ratio` (plain edit-distance ratio), not `fuzz.WRatio`, is what actually
scores candidates — that's a deliberate deviation from the spec's suggestion.
`WRatio`'s partial-ratio component treats a short Crosswalk name that's a
literal substring of the input token as a near-perfect match (e.g.
`"community"` contains `"munit"`, which WRatio scored ~90), which produced
constant false positives. Plain `ratio` only rewards genuine near-misspellings.

Two more guardrails limit fuzzy matching to keep it from firing on ordinary
prose:
- `MIN_FUZZY_NGRAM_LEN = 5` — the input token must be 5+ characters.
- `MIN_FUZZY_TARGET_LEN = 5` — it's only compared against Crosswalk names
  that are themselves 5+ characters.

These cut down on short-word noise (`"were"`, `"near"`) but don't eliminate
it entirely — see the known false positive on `"improving"` → *Imroing*
(a real, obscure language name) discussed in the task summary; tightening
this further is an open tuning question.

## 5. What confidence does *not* cover: ambiguity

When one mention resolves to two or more *different, unrelated* ISO codes
(e.g. "Paranan" matching both a live code and a deprecated one with the same
name), each candidate keeps its own independently-computed confidence — they
aren't averaged or combined. `finalize_matches` just reports all surviving
candidates (post-floor) side by side, most confident first, rather than
picking a winner. See spec §5.3 and `CONFIDENCE_SCORING.md`'s sibling doc,
`README.md`, for the output shape.

## Worked example

Input: `"Millions of Hausa speakers live in Kano."`

1. `"Hausa"` exact-matches the primary name → base **90**.
2. The word `"speakers"` is in the context-boost set → **+10**.
3. `90 + 10 = 100`, clamped to ceiling → **99**.

Input: `"The Haussa community organized a cultural fair."`

1. `"Haussa"` doesn't exact-match anything; fuzzy match against `"hausa"`
   scores 90.9 on `fuzz.ratio` → `round(90.9) − 15 = 76`, capped at 75 → **75**.
2. No context-boost words present → no change.
3. Final confidence: **75**.

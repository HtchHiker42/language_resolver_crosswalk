# Language Reference Resolver

Given a structured record (dict/JSON, or a single CSV/table row) or a plain
text string, finds anything that looks like a reference to a human language
and returns a ranked list of candidate ISO 639-3 codes with a confidence
percentage and a plain-English reason. See `LANGUAGE_RESOLVER_BUILD_SPEC.md`
for the full design.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install pandas openpyxl rapidfuzz pytest
```

## Use

```bash
python -m language_resolver "This report covers Hausa, Yoruba, and Igbo speakers."
python -m language_resolver '{"lang_code": "swa"}'
python -m language_resolver --input path/to/record.json
```

```python
from language_resolver.resolve import resolve

resolve("Hausa, Yoruba, and Igbo speakers requested translation support.")
resolve({"lang_code": "hau"})
```

## Script metadata (Lang-Script tab)

If the Crosswalk workbook has a `Lang-Script` sheet (columns: `BCP 47
Language Subtag`, `Language Name`, `Scripts Supported`, `Primary Script`),
it's loaded alongside `Crosswalk` and joined in by BCP 47 code. Every result
— including each candidate inside an ambiguous entry's `candidates` list —
gets two extra fields:

```json
{
  "iso_639_3": "hau",
  "language_name": "Hausa",
  "scripts_supported": ["Latn", "Arab"],
  "primary_script": "Latn",
  ...
}
```

A row whose BCP 47 code isn't in the `Lang-Script` tab (or that has no BCP 47
code at all) just gets `null` for both fields — this never fails a lookup.
Older Crosswalk files without a `Lang-Script` sheet at all work the same way
(every row gets `null` scripts) — the sheet is read defensively and its
absence doesn't stop `Crosswalk` from loading.

## Pointing at an updated Crosswalk file

The index builder (`crosswalk_index.py`) takes an `.xlsx` path and reads the
`Crosswalk` sheet (and `Lang-Script`, if present); it does not hard-code
anything about a specific file's contents. When the master table gets
refreshed:

- **CLI**: pass `--crosswalk /path/to/new_file.xlsx`.
- **Library**: pass `crosswalk_path="/path/to/new_file.xlsx"` to `resolve()`,
  or build an index yourself and pass it in:

  ```python
  from language_resolver.crosswalk_index import load_index
  from language_resolver.resolve import resolve

  idx = load_index("/path/to/new_file.xlsx")
  resolve(some_input, index=idx)
  ```

- **Default path**: with no override, both the CLI and `resolve()` read
  `data/Universal_Language_Code_Crosswalk_v1.2_AUDITED.xlsx` relative to the
  project root. To make a refreshed file the new default, replace that file
  in place (same filename) — no code changes needed either way, since the
  loader only assumes the sheet name (`Crosswalk`) and column headers
  described in spec section 4, not any particular file version.
- Index builds are cached per file path (`crosswalk_index.cached_index`), so
  a refreshed file with the same path won't be picked up inside a single
  long-running process without restarting it or calling `load_index()`
  directly instead of `resolve()`'s cached default.

## Tests

```bash
pytest tests/ -v
```

## Known limitations (see spec section 7 for what's intentionally out of scope)

- No non-Latin script matching (e.g. "中文" won't match Chinese).
- No macrolanguage-to-variety guessing — a macrolanguage name resolves to
  the macrolanguage code with a note, never a guessed sub-variety.
- No live web lookups; entirely offline against the bundled Crosswalk.
- Fuzzy matching only fires on n-grams and crosswalk names of 5+ characters
  (see the build summary for why) — very short misspellings of very short
  language names won't be caught.

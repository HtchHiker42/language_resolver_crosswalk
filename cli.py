"""Command-line entry point: python -m language_resolver "some text or path to JSON file"."""
from __future__ import annotations

import argparse
import json
import sys

from language_resolver.resolve import resolve


def _load_input(raw: str):
    stripped = raw.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        return json.loads(stripped)
    try:
        with open(raw, encoding="utf-8") as f:
            content = f.read()
        return json.loads(content)
    except (OSError, json.JSONDecodeError):
        return raw


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="language_resolver",
        description="Resolve free text or a structured record into ranked ISO 639-3 language candidates.",
    )
    parser.add_argument(
        "text",
        nargs="?",
        help="Text to scan, or a path to a JSON file containing a structured record.",
    )
    parser.add_argument(
        "--input",
        dest="input_flag",
        help="Same as the positional argument; text or a path to a JSON file.",
    )
    parser.add_argument(
        "--crosswalk",
        dest="crosswalk_path",
        help="Path to the Crosswalk .xlsx file (defaults to the bundled data/ copy).",
    )
    args = parser.parse_args(argv)

    raw = args.input_flag or args.text
    if raw is None:
        parser.error("provide text as a positional argument or via --input")

    data = _load_input(raw)
    results = resolve(data, crosswalk_path=args.crosswalk_path)
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

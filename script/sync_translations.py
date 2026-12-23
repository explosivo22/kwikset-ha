"""Bring every translation into step with strings.json.

``translations/en.json`` becomes a copy of ``strings.json`` (custom integrations load it,
not strings.json). Every other language gains each key it lacks, in English, as
CODING_STANDARDS.md §11 allows, and loses each key strings.json no longer has. Text
already translated is kept; a copy of the old English (text equal to what en.json held)
takes the new English. Run it after changing strings.json, then translate what it
reports as added:

    python script/sync_translations.py
"""

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any

PACKAGE = Path(__file__).resolve().parent.parent / "custom_components" / "kwikset"


def sync(
    strings: dict[str, Any],
    translation: dict[str, Any],
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return ``translation`` with ``strings``' keys, in ``strings``' order.

    A key both have keeps the translation's text, unless that text is ``previous``'
    English for the key (an untranslated copy), which takes the new English. A key
    only ``strings`` has gets its English text. ``Any``: a strings tree nests text at
    any depth.
    """
    previous = previous or {}
    synced: dict[str, Any] = {}
    for key, english in strings.items():
        current = translation.get(key)
        old = previous.get(key)
        if isinstance(english, dict):
            synced[key] = sync(
                english,
                current if isinstance(current, dict) else {},
                old if isinstance(old, dict) else {},
            )
        elif isinstance(current, str) and current != old:
            synced[key] = current
        else:
            synced[key] = english
    return synced


def changed_keys(
    before: dict[str, Any], after: dict[str, Any]
) -> tuple[set[str], set[str]]:
    """Return the dotted keys ``after`` added to and removed from ``before``."""
    old, new = _flat_keys(before), _flat_keys(after)
    return new - old, old - new


def _flat_keys(tree: dict[str, Any], prefix: str = "") -> set[str]:
    """Return the dotted path of every text in a strings tree."""
    keys: set[str] = set()
    for key, value in tree.items():
        if isinstance(value, dict):
            keys |= _flat_keys(value, f"{prefix}{key}.")
        else:
            keys.add(f"{prefix}{key}")
    return keys


def _write(path: Path, tree: dict[str, Any]) -> None:
    """Write a strings tree as the repo formats its JSON."""
    path.write_text(
        json.dumps(tree, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Sync the translations; print each changed key once; return the exit status.

    Each line names a key and the languages it changed in, or "every language".
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--package", type=Path, default=PACKAGE)
    args = parser.parse_args(argv)

    strings = json.loads((args.package / "strings.json").read_text(encoding="utf-8"))
    english = args.package / "translations" / "en.json"
    # Read before en.json is rewritten: it tells an English copy from a translation
    previous = (
        json.loads(english.read_text(encoding="utf-8")) if english.exists() else {}
    )
    paths = sorted((args.package / "translations").glob("*.json"))
    report: dict[tuple[str, str], list[str]] = {}
    for path in paths:
        before = json.loads(path.read_text(encoding="utf-8"))
        after = strings if path.stem == "en" else sync(strings, before, previous)
        added, removed = changed_keys(before, after)
        # Changed text counts too: English replaced whole, or an English copy refreshed
        added |= {
            key
            for key in _flat_keys(after)
            if _text(before, key) not in (None, _text(after, key))
        }
        if after != before:
            _write(path, after)
        for change, keys in (("added", added), ("removed", removed)):
            for key in keys:
                report.setdefault((change, key), []).append(path.stem)
    for (change, key), languages in sorted(report.items()):
        where = (
            "every language" if len(languages) == len(paths) else ", ".join(languages)
        )
        print(f"{change} {key}: {where}")
    return 0


def _text(tree: dict[str, Any], dotted: str) -> Any:
    """Return the value at a dotted key, or None where the path is missing."""
    node: Any = tree
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


if __name__ == "__main__":
    raise SystemExit(main())

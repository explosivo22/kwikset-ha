"""Tests for script/sync_translations.py."""

import json
from pathlib import Path
from typing import Any

import pytest

from script.sync_translations import changed_keys, main, sync

STRINGS: dict[str, Any] = {
    "title": "Kwikset Smart Locks",
    "config": {"error": {"invalid_auth": "Wrong password", "new_error": "New"}},
}


def test_sync_keeps_translated_text_and_fills_the_rest_in_english() -> None:
    """Translated text stays, a missing key comes in English, a dropped key goes."""
    german = {
        "title": "Kwikset Smart Locks",
        "config": {"error": {"invalid_auth": "Falsches Passwort", "old_error": "Alt"}},
    }

    assert sync(STRINGS, german) == {
        "title": "Kwikset Smart Locks",
        "config": {"error": {"invalid_auth": "Falsches Passwort", "new_error": "New"}},
    }


def test_sync_replaces_a_text_where_strings_now_has_a_section() -> None:
    """A key that became a section takes the English section."""
    assert sync({"a": {"b": "B"}}, {"a": "was text"}) == {"a": {"b": "B"}}


def test_sync_refreshes_a_copy_of_the_old_english() -> None:
    """Text equal to the old English takes the new English; a translation stays."""
    previous = {
        "config": {"error": {"invalid_auth": "Bad password", "new_error": "Old"}}
    }
    german = {
        "config": {"error": {"invalid_auth": "Falsches Passwort", "new_error": "Old"}}
    }

    assert sync(STRINGS, german, previous)["config"]["error"] == {
        "invalid_auth": "Falsches Passwort",
        "new_error": "New",
    }


def test_changed_keys() -> None:
    """Added and removed keys are reported by their dotted path."""
    added, removed = changed_keys({"a": {"x": "1"}}, {"a": {"y": "2"}})

    assert (added, removed) == ({"a.y"}, {"a.x"})


def _package(tmp_path: Path, translations: dict[str, dict[str, Any]]) -> Path:
    """Write a package folder holding STRINGS and the given translations."""
    (tmp_path / "translations").mkdir()
    (tmp_path / "strings.json").write_text(json.dumps(STRINGS), encoding="utf-8")
    for lang, tree in translations.items():
        (tmp_path / "translations" / f"{lang}.json").write_text(
            json.dumps(tree), encoding="utf-8"
        )
    return tmp_path


def _read(package: Path, lang: str) -> Any:
    """Return a translation file's JSON."""
    return json.loads((package / "translations" / f"{lang}.json").read_text("utf-8"))


def test_main_syncs_every_language_and_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """English becomes strings.json; other languages gain the missing keys."""
    package = _package(
        tmp_path,
        {
            "en": {"title": "Old title"},
            "de": {"config": {"error": {"invalid_auth": "Falsches Passwort"}}},
        },
    )

    assert main(["--package", str(package)]) == 0

    assert _read(package, "en") == STRINGS
    assert _read(package, "de")["config"]["error"] == {
        "invalid_auth": "Falsches Passwort",
        "new_error": "New",
    }
    out = capsys.readouterr().out.splitlines()
    # Each key once: with the languages it reached, or all of them
    assert "added config.error.invalid_auth: en" in out
    assert "added config.error.new_error: every language" in out
    assert "added title: every language" in out


def test_main_leaves_files_in_step_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing is rewritten or reported when every file already matches."""
    package = _package(tmp_path, {"en": STRINGS, "fr": STRINGS})
    french = package / "translations" / "fr.json"
    original = french.read_text(encoding="utf-8")

    assert main(["--package", str(package)]) == 0

    assert french.read_text(encoding="utf-8") == original
    assert capsys.readouterr().out == ""


def test_main_refreshes_english_copies_and_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A language still holding en.json's old text gets strings.json's new text."""
    old_english = {
        "title": "Old title",
        "config": {"error": {"invalid_auth": "Wrong password", "new_error": "New"}},
    }
    package = _package(tmp_path, {"en": old_english, "nl": old_english})

    assert main(["--package", str(package)]) == 0

    assert _read(package, "nl") == STRINGS
    out = capsys.readouterr().out
    assert "added title: every language" in out
    assert "invalid_auth" not in out


def test_main_reports_a_removed_key_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A key strings.json dropped is reported once, with the languages that held it."""
    package = _package(
        tmp_path,
        {"en": {**STRINGS, "old": "Old"}, "de": STRINGS, "fr": {**STRINGS, "old": "x"}},
    )

    assert main(["--package", str(package)]) == 0

    assert capsys.readouterr().out.splitlines() == ["removed old: en, fr"]

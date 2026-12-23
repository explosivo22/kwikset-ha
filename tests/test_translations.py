"""Tests that the strings and their 15 translations stay complete and in step."""

import json
from pathlib import Path
import re
from typing import Any

import pytest

PACKAGE = Path(__file__).parent.parent / "custom_components" / "kwikset"
TRANSLATIONS = sorted((PACKAGE / "translations").glob("*.json"))
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _load(path: Path) -> dict[str, Any]:
    """Return a strings file's JSON (``Any`` values: it nests text at any depth)."""
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _texts(tree: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten a strings tree to ``{"a.b.c": text}``."""
    flat: dict[str, str] = {}
    for key, value in tree.items():
        if isinstance(value, dict):
            flat |= _texts(value, f"{prefix}{key}.")
        else:
            flat[f"{prefix}{key}"] = value
    return flat


STRINGS = _texts(_load(PACKAGE / "strings.json"))


def test_there_are_15_translations() -> None:
    """Every language the integration has shipped is still there."""
    assert len(TRANSLATIONS) == 15


def test_english_is_the_strings_file() -> None:
    """Custom integrations load ``translations/en.json``, so it must match strings.json."""
    assert _texts(_load(PACKAGE / "translations" / "en.json")) == STRINGS


@pytest.mark.parametrize("path", TRANSLATIONS, ids=lambda path: path.stem)
def test_translation_matches_the_strings(path: Path) -> None:
    """A translation has exactly the strings' keys, each with the same placeholders."""
    texts = _texts(_load(path))

    assert texts.keys() == STRINGS.keys()
    for key, text in texts.items():
        assert set(PLACEHOLDER.findall(text)) == set(
            PLACEHOLDER.findall(STRINGS[key])
        ), key


@pytest.mark.parametrize(
    "key",
    [
        *(
            f"config.step.{step}.title"
            for step in ("user", "mfa", "select_home", "reauth_confirm", "reconfigure")
        ),
        *(
            f"config.error.{error}"
            for error in ("invalid_auth", "invalid_mfa", "cannot_connect", "unknown")
        ),
        *(
            f"config.abort.{reason}"
            for reason in ("already_configured", "no_available_homes", "wrong_account")
        ),
        "options.step.init.data.refresh_interval",
        *(
            f"exceptions.{key}.message"
            for key in ("reauth_required", "cannot_connect", "api_error")
        ),
    ],
)
def test_every_string_the_code_uses_exists(key: str) -> None:
    """Each step, error, abort reason and exception the code raises has text."""
    assert key in STRINGS


@pytest.mark.parametrize(
    "reason", ["reauth_successful", "reconfigure_successful", "already_in_progress"]
)
def test_central_abort_reasons_are_not_repeated(reason: str) -> None:
    """HA translates these itself; repeating them is a hassfest error (§8)."""
    assert f"config.abort.{reason}" not in STRINGS


@pytest.mark.parametrize(
    "key",
    [key for key in STRINGS if key.startswith("exceptions.")],
    ids=lambda key: key.split(".")[1],
)
def test_exception_messages_are_sentences(key: str) -> None:
    """Each English exception message ends with a period.

    Or with a placeholder: one holding the cloud's own text (``{reason}``) may end
    with its own period.
    """
    assert STRINGS[key].endswith((".", "}")), key

"""Tests that the ruff configs keep every ban in force."""

from collections.abc import Mapping
from pathlib import Path
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _banned(ruff: Mapping[str, Any]) -> set[str]:
    """Return the APIs a ruff config bans; ``Any`` because it is parsed TOML."""
    bans: dict[str, object] = ruff["lint"]["flake8-tidy-imports"]["banned-api"]
    return set(bans)


def test_tests_ban_everything_the_package_bans_but_tests() -> None:
    """tests/ruff.toml replaces the root banned-api table, so it must repeat it.

    Ruff doesn't merge that table through `extend`, so a ban missing here is not
    enforced in tests at all. Only the `tests` ban is lifted, so tests can share
    tests/common.py.
    """
    root = _banned(tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["ruff"])
    tests = _banned(tomllib.loads((ROOT / "tests/ruff.toml").read_text()))

    missing = root - tests - {"tests"}

    assert not missing, f"tests/ruff.toml doesn't ban {sorted(missing)}"
    assert "tests" not in tests

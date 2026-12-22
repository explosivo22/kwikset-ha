"""Show where our copied ruff and mypy settings differ from Home Assistant core's.

CODING_STANDARDS.md §2-3: pyproject.toml and tests/ruff.toml copy core's settings
unchanged at the pinned version, apart from the deviations listed here. Run it after
moving the pytest-homeassistant pin, and copy whatever it reports:

    python script/diff_core_config.py "$(script/core_checkout.sh)"
"""

import argparse
from collections.abc import Mapping, Sequence
import configparser
from pathlib import Path
import sys
import tomllib
from typing import Any

REPO = Path(__file__).resolve().parent.parent

# Our own entries; core's per-file-ignores name core's paths
OUR_RUFF_LINT_KEYS = frozenset({"per-file-ignores"})
# Core's settings for its own checkout, and extra_checks, which --strict turns on
CORE_ONLY_MYPY_KEYS = frozenset(
    {"mypy_path", "plugins", "native_parser", "num_workers", "extra_checks"}
)
OUR_MYPY_KEYS = frozenset({"strict", "explicit_package_bases"})
MYPY_LIST_KEYS = frozenset({"enable_error_code", "disable_error_code"})
# Our tests/ruff.toml adds this first-party package to core's list
OUR_FIRST_PARTY = "custom_components"

type Config = Mapping[str, Any]
"""Parsed TOML; ``Any`` because its shape is whatever the file holds."""


def _differences(label: str, ours: Config, core: Config) -> list[str]:
    """Return a line for each key whose value differs, is missing or is extra."""
    lines = []
    for key in sorted(set(ours) | set(core)):
        if key not in ours:
            lines.append(f"{label}: missing {key} = {core[key]!r}")
        elif key not in core:
            lines.append(f"{label}: core has no {key} (ours: {ours[key]!r})")
        elif ours[key] != core[key]:
            lines.append(f"{label}: {key} is {ours[key]!r}, core has {core[key]!r}")
    return lines


def _without(config: Config, keys: frozenset[str]) -> dict[str, Any]:
    return {key: value for key, value in config.items() if key not in keys}


def ruff_differences(ours: Config, core: Config) -> list[str]:
    """Compare pyproject.toml's [tool.ruff] with core's."""
    ours_ruff, core_ruff = ours["tool"]["ruff"], core["tool"]["ruff"]
    return _differences(
        "[tool.ruff]",
        {"required-version": ours_ruff.get("required-version")},
        {"required-version": core_ruff.get("required-version")},
    ) + _differences(
        "[tool.ruff.lint]",
        _without(ours_ruff["lint"], OUR_RUFF_LINT_KEYS),
        _without(core_ruff["lint"], OUR_RUFF_LINT_KEYS),
    )


def tests_ruff_differences(ours: Config, core: Config, core_root: Config) -> list[str]:
    """Compare tests/ruff.toml with core's, allowing for our two changes.

    It repeats every root ban but ``tests`` (ruff replaces the table here), and
    lists ``custom_components`` as first-party.
    """
    expected = {key: value for key, value in core.items() if key != "lint"}
    lint = dict(core["lint"])
    root_bans = core_root["tool"]["ruff"]["lint"]["flake8-tidy-imports"]["banned-api"]
    lint["flake8-tidy-imports"] = {
        "banned-api": {
            **{key: value for key, value in root_bans.items() if key != "tests"},
            **core["lint"]["flake8-tidy-imports"]["banned-api"],
        }
    }
    isort = dict(lint["isort"])
    isort["known-first-party"] = [OUR_FIRST_PARTY, *isort["known-first-party"]]
    lint["isort"] = isort
    expected["lint"] = lint
    return _differences("tests/ruff.toml", ours, expected)


def _ini_value(key: str, value: str) -> object:
    """Return a mypy.ini value as pyproject.toml writes it."""
    if value in {"true", "false"}:
        return value == "true"
    if key in MYPY_LIST_KEYS:
        return [item.strip() for item in value.split(",")]
    return value


def mypy_differences(ours: Config, core_ini: str) -> list[str]:
    """Compare pyproject.toml's [tool.mypy] with mypy.ini's global [mypy]."""
    parser = configparser.ConfigParser()
    parser.read_string(core_ini)
    core = {
        key: _ini_value(key, value)
        for key, value in parser["mypy"].items()
        if key not in CORE_ONLY_MYPY_KEYS
    }
    return _differences(
        "[tool.mypy]", _without(ours["tool"]["mypy"], OUR_MYPY_KEYS), core
    )


def all_differences(repo: Path, core: Path) -> list[str]:
    """Return every difference between the repo's copies and the core checkout."""

    def toml(path: Path) -> Config:
        return tomllib.loads(path.read_text(encoding="utf-8"))

    ours, core_root = toml(repo / "pyproject.toml"), toml(core / "pyproject.toml")
    return (
        ruff_differences(ours, core_root)
        + tests_ruff_differences(
            toml(repo / "tests/ruff.toml"), toml(core / "tests/ruff.toml"), core_root
        )
        + mypy_differences(ours, (core / "mypy.ini").read_text(encoding="utf-8"))
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Print the differences; return 1 if there are any."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("core", type=Path, help="a core checkout (core_checkout.sh)")
    parser.add_argument("--repo", type=Path, default=REPO)
    args = parser.parse_args(argv)
    lines = all_differences(args.repo, args.core)
    for line in lines:
        print(line)
    if lines:
        return 1
    print("The ruff and mypy settings match core's")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Tests for script/diff_core_config.py, on small repo and core copies."""

from pathlib import Path

import pytest

from script.diff_core_config import main

CORE_PYPROJECT = """\
[tool.ruff]
required-version = ">=0.17.5"

[tool.ruff.lint]
select = ["D", "E"]
ignore = ["E501"]

[tool.ruff.lint.flake8-tidy-imports.banned-api]
"tests".msg = "You should not import tests"
"pytz".msg = "use zoneinfo instead"

[tool.ruff.lint.isort]
known-first-party = ["homeassistant"]

[tool.ruff.lint.per-file-ignores]
"homeassistant/scripts/*" = ["T201"]
"""

CORE_TESTS_RUFF = """\
extend = "../pyproject.toml"

[lint]
extend-ignore = ["SLF001"]

[lint.flake8-tidy-imports.banned-api]
"voluptuous".msg = "use probatio instead"

[lint.isort]
known-first-party = ["homeassistant", "tests"]
"""

CORE_MYPY = """\
[mypy]
python_version = 3.14
plugins = pydantic.mypy
strict_equality = true
enable_error_code = deprecated, explicit-override
"""

OUR_PYPROJECT = """\
[tool.ruff]
required-version = ">=0.17.5"

[tool.ruff.lint]
select = ["D", "E"]
ignore = ["E501"]

[tool.ruff.lint.flake8-tidy-imports.banned-api]
"tests".msg = "You should not import tests"
"pytz".msg = "use zoneinfo instead"

[tool.ruff.lint.isort]
known-first-party = ["homeassistant"]

[tool.ruff.lint.per-file-ignores]
"tests/**" = ["S101"]

[tool.mypy]
python_version = "3.14"
strict = true
explicit_package_bases = true
strict_equality = true
enable_error_code = ["deprecated", "explicit-override"]
"""

OUR_TESTS_RUFF = """\
extend = "../pyproject.toml"

[lint]
extend-ignore = ["SLF001"]

[lint.flake8-tidy-imports.banned-api]
"pytz".msg = "use zoneinfo instead"
"voluptuous".msg = "use probatio instead"

[lint.isort]
known-first-party = ["custom_components", "homeassistant", "tests"]
"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


@pytest.fixture
def core(tmp_path: Path) -> Path:
    """Return a core checkout holding the three copied configs."""
    return _write(
        tmp_path / "core",
        {
            "pyproject.toml": CORE_PYPROJECT,
            "tests/ruff.toml": CORE_TESTS_RUFF,
            "mypy.ini": CORE_MYPY,
        },
    )


def _repo(tmp_path: Path, pyproject: str, tests_ruff: str = OUR_TESTS_RUFF) -> Path:
    return _write(
        tmp_path / "repo",
        {"pyproject.toml": pyproject, "tests/ruff.toml": tests_ruff},
    )


def _run(repo: Path, core: Path) -> int:
    return main([str(core), "--repo", str(repo)])


def test_our_deviations_are_not_differences(
    tmp_path: Path, core: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Our per-file-ignores, mypy additions and tests changes all pass."""
    assert _run(_repo(tmp_path, OUR_PYPROJECT), core) == 0
    assert "match core's" in capsys.readouterr().out


def test_a_changed_ruff_setting_is_reported(
    tmp_path: Path, core: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ruff table that no longer matches core's is named with both values."""
    repo = _repo(tmp_path, OUR_PYPROJECT.replace('ignore = ["E501"]', "ignore = []"))

    assert _run(repo, core) == 1
    assert (
        "[tool.ruff.lint]: ignore is [], core has ['E501']" in capsys.readouterr().out
    )


def test_a_missing_mypy_setting_is_reported(
    tmp_path: Path, core: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A core mypy setting we don't copy is reported; core-only ones are not."""
    repo = _repo(tmp_path, OUR_PYPROJECT.replace("strict_equality = true\n", ""))

    assert _run(repo, core) == 1
    out = capsys.readouterr().out
    assert "[tool.mypy]: missing strict_equality = True" in out
    assert "plugins" not in out


def test_a_ban_missing_from_tests_is_reported(
    tmp_path: Path, core: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """tests/ruff.toml must repeat every root ban but tests."""
    tests_ruff = OUR_TESTS_RUFF.replace('"pytz".msg = "use zoneinfo instead"\n', "")

    assert _run(_repo(tmp_path, OUR_PYPROJECT, tests_ruff), core) == 1
    assert "tests/ruff.toml: lint is" in capsys.readouterr().out


def test_an_extra_setting_is_reported(
    tmp_path: Path, core: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A setting core doesn't have is reported too."""
    repo = _repo(tmp_path, OUR_PYPROJECT + "warn_unreachable = true\n")

    assert _run(repo, core) == 1
    assert "core has no warn_unreachable" in capsys.readouterr().out

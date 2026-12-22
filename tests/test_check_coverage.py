"""Tests for script/check_coverage.py."""

from pathlib import Path

import pytest

from script.check_coverage import coverage_floor, main, modules_below


def _report(**percent_by_file: float) -> dict[str, object]:
    """Return a coverage JSON report with the given per-file percentages."""
    return {
        "files": {
            name: {"summary": {"percent_covered": percent}}
            for name, percent in percent_by_file.items()
        }
    }


def test_modules_below_lists_only_the_modules_under_the_floor() -> None:
    """Each module is held to the floor on its own, not through the total."""
    report = _report(**{"a.py": 100.0, "b.py": 94.9, "c.py": 95.0})

    assert modules_below(report, 95.0) == {"b.py": 94.9}


def test_coverage_floor_reads_fail_under(tmp_path: Path) -> None:
    """The floor is the fail_under the total is held to."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text("[tool.coverage.report]\nfail_under = 95\n")

    assert coverage_floor(pyproject) == 95.0


def test_main_fails_when_a_module_is_below_the_floor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The check exits non-zero and names each module under the floor."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text("[tool.coverage.report]\nfail_under = 95\n")
    report = tmp_path / "coverage.json"
    report.write_text('{"files": {"lock.py": {"summary": {"percent_covered": 80}}}}')

    assert main([str(report), "--pyproject", str(pyproject)]) == 1
    assert "lock.py: 80.00%" in capsys.readouterr().out


def test_main_passes_when_every_module_meets_the_floor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The check exits zero when no module is under the floor."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text("[tool.coverage.report]\nfail_under = 95\n")
    report = tmp_path / "coverage.json"
    report.write_text('{"files": {"lock.py": {"summary": {"percent_covered": 95}}}}')

    assert main([str(report), "--pyproject", str(pyproject)]) == 0
    assert "at least 95" in capsys.readouterr().out

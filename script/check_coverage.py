"""Fail when any module of the integration is below the coverage floor.

coverage.py's fail_under only checks the total, and CODING_STANDARDS.md §13 holds every
module to it. Run after pytest wrote a JSON report:

    pytest tests/ --cov --cov-report=json
    python script/check_coverage.py coverage.json
"""

import argparse
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import sys
import tomllib
from typing import Any

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def coverage_floor(pyproject: Path) -> float:
    """Return the ``fail_under`` in ``[tool.coverage.report]``."""
    config = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return float(config["tool"]["coverage"]["report"]["fail_under"])


def modules_below(report: Mapping[str, Any], floor: float) -> dict[str, float]:
    """Return each module in a coverage JSON report covered less than ``floor``."""
    return {
        name: float(file["summary"]["percent_covered"])
        for name, file in report["files"].items()
        if file["summary"]["percent_covered"] < floor
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Check the report given; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="coverage JSON report")
    parser.add_argument("--pyproject", type=Path, default=PYPROJECT)
    args = parser.parse_args(argv)
    floor = coverage_floor(args.pyproject)
    below = modules_below(json.loads(args.report.read_text(encoding="utf-8")), floor)
    if below:
        print(f"Modules covered less than {floor:g}%:")
        for name, percent in sorted(below.items()):
            print(f"  {name}: {percent:.2f}%")
        return 1
    print(f"Every module is covered at least {floor:g}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())

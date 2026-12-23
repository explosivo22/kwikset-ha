#!/usr/bin/env bash
# Run every gate CODING_STANDARDS.md §14 names that runs in Python; hassfest
# and the Marketplace validator (hacs/action) run as their own CI jobs. CI, the canary, CLAUDE.md and the
# kwikset-implementer agent all run this, so the gate lives in one place.
# Every gate runs even when an earlier one fails, so one run shows them all.
#
#   script/gate.sh
set -uo pipefail
cd "$(dirname "$0")/.."

# Run the tools from this checkout's .venv (linked in by script/worktree.sh), or else
# the main checkout's: a bare git worktree has none of its own
venv=.venv
if [[ ! -x "$venv/bin/python" ]]; then
  venv="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/.venv"
fi
if [[ -x "$venv/bin/python" ]]; then
  PATH="$(cd "$venv" && pwd)/bin:$PATH"
fi

paths=(custom_components/kwikset tests script)
failed=()

run() {
  echo "::group::$*"
  if ! "$@"; then
    failed+=("$*")
  fi
  echo "::endgroup::"
}

run ruff check "${paths[@]}"
run ruff format --check "${paths[@]}"
run mypy --strict "${paths[@]}"
run pytest tests/ --tb=short --cov --cov-report=term-missing --cov-report=json
run python script/check_coverage.py coverage.json

if ((${#failed[@]})); then
  printf 'Failed gates:\n' >&2
  printf '  %s\n' "${failed[@]}" >&2
  exit 1
fi
echo "Every gate passed"

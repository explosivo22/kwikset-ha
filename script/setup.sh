#!/usr/bin/env bash
# Make the active environment hold exactly what CI installs from
# requirements_dev.txt: missing packages are added, others are removed, and
# versions move to what a fresh resolve picks today (as CI's does).
#
#   script/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

resolved=$(mktemp)
trap 'rm -f "$resolved"' EXIT
# uv itself is kept: in a venv it is one of the packages sync would remove
{ cat requirements_dev.txt; echo uv; } \
  | uv pip compile --quiet --no-header - -o "$resolved"
uv pip sync "$resolved"

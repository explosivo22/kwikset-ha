#!/usr/bin/env bash
# Run hassfest on the integration, as CI's hassfest job does, from core's
# source at the pinned version (or the version given). hassfest ships as
# core's packages/hassfest, not on PyPI, so it runs from a core checkout, in
# a venv of its own there: requirements_dev.txt plus the tools core's hassfest
# image adds (tqdm, pipdeptree), at core's pins.
#
#   script/hassfest.sh [version]
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
core=$("$repo/script/core_checkout.sh" "$@")
cd "$core"

pin() { grep -m1 "^$1==" requirements_test.txt; }
if [[ ! -x .venv/bin/python ]]; then
  uv venv --quiet --python 3.14 .venv >&2
  uv pip install --quiet --python .venv/bin/python \
    -r "$repo/requirements_dev.txt" "$(pin tqdm)" "$(pin pipdeptree)" >&2
fi
PYTHONPATH=packages/hassfest .venv/bin/python -m script.hassfest --action validate \
  --integration-path "$repo/custom_components/kwikset"

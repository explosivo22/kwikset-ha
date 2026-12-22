#!/usr/bin/env bash
# Print the path of a sparse checkout of Home Assistant core at a tag, cloning
# it on first use. It holds what this repo copies or runs from core: the ruff
# and mypy settings, hassfest, and the strings hassfest checks categories with.
#
#   script/core_checkout.sh            # the version pytest-homeassistant pins
#   script/core_checkout.sh 2027.1.0b1
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)

version=${1:-$(sed -n 's/^pytest-homeassistant\[[a-z]*\]==//p' "$repo/requirements_dev.txt")}
if [[ -z $version ]]; then
  echo "No pytest-homeassistant pin in requirements_dev.txt; pass a version" >&2
  exit 1
fi
core="${XDG_CACHE_HOME:-$HOME/.cache}/kwikset-ha/core-$version"

if [[ ! -d $core/.git ]]; then
  rm -rf "$core"
  git clone --quiet --depth 1 --branch "$version" --filter=blob:none --sparse \
    https://github.com/home-assistant/core.git "$core" >&2
fi
# Set every run, so a cache made before a path was added still gets it
git -C "$core" sparse-checkout set --no-cone \
  /script/ /packages/hassfest/ /pyproject.toml /mypy.ini /tests/ruff.toml \
  /requirements_test.txt /homeassistant/components/homeassistant/strings.json >&2
echo "$core"

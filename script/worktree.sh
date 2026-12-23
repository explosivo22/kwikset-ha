#!/usr/bin/env bash
# Make a git worktree for a branch under .worktrees/, so other sessions keep the main
# checkout, with the main checkout's .venv and (git-excluded) CLAUDE.md linked in:
# pytest, ruff and mypy then run there as they do in the main checkout. A new branch
# is cut from the base, by default the 0.9.0 rewrite's long-lived branch.
#
#   script/worktree.sh rewrite/05-access-codes [base]
set -euo pipefail
branch=${1:?usage: script/worktree.sh <branch> [base]}
base=${2:-origin/rewrite/aiokwikset-0.9}
main=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
dir="$main/.worktrees/${branch//\//-}"

git -C "$main" fetch --quiet origin
if git -C "$main" show-ref --verify --quiet "refs/heads/$branch"; then
  git -C "$main" worktree add "$dir" "$branch"
else
  git -C "$main" worktree add -b "$branch" "$dir" "$base"
fi
for name in .venv CLAUDE.md; do
  if [[ -e "$main/$name" && ! -e "$dir/$name" ]]; then
    ln -s "$main/$name" "$dir/$name"
  fi
done
echo "$dir"

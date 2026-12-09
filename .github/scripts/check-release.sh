#!/usr/bin/env bash
set -euo pipefail

tag=$1
if [[ $tag != v* ]] || ! git check-ref-format "refs/tags/$tag"; then
  echo "Expected a v-prefixed release tag" >&2
  exit 1
fi

commit=$(git rev-parse --verify "refs/tags/$tag^{commit}")
if ! git merge-base --is-ancestor "$commit" "$GITHUB_SHA"; then
  echo "Release tag must point to a commit on main" >&2
  exit 1
fi

passed=$(gh api --method GET "repos/$GITHUB_REPOSITORY/actions/workflows/ci.yml/runs" \
  -f branch=main -f event=push -f head_sha="$commit" -f status=success -F per_page=1 \
  --jq '.workflow_runs[] | select(.conclusion == "success") | .head_sha')
if [[ $passed != "$commit" ]]; then
  echo "Release commit must have a successful CI run on main" >&2
  exit 1
fi

printf 'commit=%s\n' "$commit" >> "$GITHUB_OUTPUT"

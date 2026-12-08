#!/usr/bin/env bash
set -euo pipefail

pr=${1:-}
head=${2:-}
repo=navet-app/navet

if [[ ! "$pr" =~ ^[1-9][0-9]*$ || ! "$head" =~ ^[a-f0-9]{40}$ ]]; then
  echo 'Provide a pull request number and the full approved head SHA.' >&2
  exit 1
fi

current_head=$(gh api "repos/$repo/pulls/$pr" --jq '
  select(.state == "open" and .base.ref == "main" and
    .head.repo != null and .head.repo.full_name != .base.repo.full_name) | .head.sha
')
if [[ "$current_head" != "$head" ]]; then
  echo "PR #$pr must be an open fork PR against main at the approved SHA." >&2
  exit 1
fi

remote="https://github.com/$repo.git"
git fetch --no-tags "$remote" "refs/pull/$pr/head"
if [[ "$(git rev-parse FETCH_HEAD)" != "$head" ]]; then
  echo "PR #$pr changed before its head was fetched. Review its new SHA." >&2
  exit 1
fi

fork_point=$(git merge-base HEAD "$head")
if ! git diff --quiet "$fork_point" "$head" -- .github/workflows; then
  echo "PR #$pr changes GitHub workflows. Review those changes on a maintainer branch." >&2
  exit 1
fi

ref="refs/heads/fork-preview-$pr-$head"
git push --force-with-lease="$ref:" "$remote" "$head:$ref"
printf 'Requested Cloudflare previews for PR #%s at %s.\n' "$pr" "$head"

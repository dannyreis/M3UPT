#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "Usage: $0 <commit-message> <pathspec> [<pathspec>...]" >&2
  exit 1
fi

COMMIT_MSG="$1"
shift

git add -- "$@"

if git diff --cached --quiet; then
  echo "No changes to commit."
  exit 0
fi

git commit -m "$COMMIT_MSG"

BRANCH="${GITHUB_REF_NAME:-main}"
MAX_RETRIES=5

for attempt in $(seq 1 "$MAX_RETRIES"); do
  git pull --rebase --autostash origin "$BRANCH"
  if git push origin "$BRANCH"; then
    exit 0
  fi
  echo "Push failed (attempt ${attempt}/${MAX_RETRIES}); retrying..." >&2
  sleep $((attempt * 2))
done

echo "Failed to push after ${MAX_RETRIES} attempts." >&2
exit 1

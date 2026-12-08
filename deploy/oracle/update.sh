#!/usr/bin/env bash
# Update the site to the latest GitHub version (this replaces Railway's "Deploy Latest Commit").
set -euo pipefail
cd "$(dirname "$0")"
git -C ../.. pull --ff-only
export GIT_SHA="$(git -C ../.. rev-parse HEAD)"
docker compose up -d --build
docker image prune -f >/dev/null
echo "Updated to version ${GIT_SHA:0:7}"

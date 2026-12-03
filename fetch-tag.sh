#!/usr/bin/env bash
set -euo pipefail

git fetch --tags

latest_tag="$(git describe --tags --abbrev=0)"

echo "Switching to latest tag: ${latest_tag}"
git switch --detach "${latest_tag}"

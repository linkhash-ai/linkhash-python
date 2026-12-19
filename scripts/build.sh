#!/usr/bin/env bash
# Build the three packages' distributions (a source archive, then the wheel from it) into one folder, the same files
# every time from the same commit: the build tools at the versions and hashes build-constraints.txt names, and every
# file's time set to the commit's (SOURCE_DATE_EPOCH), and the build run on Python 3.13, as CI and the release run it,
# whatever Python is installed here (uv fetches 3.13 if it isn't). CI builds twice and compares; the release
# publishes this.
#
#   scripts/build.sh dist
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:?usage: scripts/build.sh OUT_DIR}"
SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
export SOURCE_DATE_EPOCH
for p in packages/linkhash packages/linkhash-provo packages/linkhash-provo-sdk-check; do
  uv build "$p" --python 3.13 --out-dir "$out" --build-constraints build-constraints.txt --require-hashes
done

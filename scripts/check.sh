#!/usr/bin/env bash
# Every check the repository has, as CI runs them, with the same tools at the same versions: lint and format, the
# workflows, types, secrets, known vulnerabilities in the dependencies, the tests with each package's coverage floor
# ([tool.coverage.report] fail_under in its pyproject.toml: raise it as coverage grows, never lower it to pass), and
# the quickstart. CI also runs the core's tests and the library's unit tests on macOS and Windows, the library's tests
# once per install (scripts/test_installs.py), the lowest dependency versions allowed, and two builds compared.
#
#   scripts/check.sh           # everything: about four minutes on a recent laptop
#   scripts/check.sh --fast    # all but the tests, the quickstart and the vulnerability scan: under a minute
#
# The vulnerability scan asks PyPI's advisory service about each third-party package and version the lock files
# name; the repository's own packages are left out of what it sends.
set -euo pipefail
cd "$(dirname "$0")/.."
fast=false; [[ "${1:-}" == "--fast" ]] && fast=true
PACKAGES=(packages/linkhash packages/linkhash-provo packages/linkhash-provo-sdk-check)
step() { printf '\n== %s\n' "$*"; }
scratch=$(mktemp -d)  # this run's temporary files, removed however it ends
trap 'rm -rf "$scratch"' EXIT

step "lint and format"
uvx ruff@0.17.8 check .
uvx ruff@0.17.8 format --check .
for p in "${PACKAGES[@]}"; do (cd "$p" && uvx ruff@0.17.8 check . && uvx ruff@0.17.8 format --check .); done

step "the workflows (syntax, expressions, security)"
uvx --from actionlint-py@1.7.12.25 actionlint
uvx zizmor@1.33.1 --offline --quiet .github/workflows

step "secrets (accepted ones are in .secrets.baseline)"
git ls-files -z | xargs -0 uvx --from detect-secrets@1.5.0 detect-secrets-hook --baseline .secrets.baseline

step "types"
(cd packages/linkhash && uv sync --locked -q && uvx pyright@1.1.414)
(cd packages/linkhash-provo && uv sync --locked -q --group x402 --group rails --group ap2 && uvx pyright@1.1.414)
(cd packages/linkhash-provo-sdk-check && uv sync --locked -q && uvx pyright@1.1.414)

$fast && { step "fast checks passed"; exit 0; }

step "known vulnerabilities in the dependencies"
for p in "${PACKAGES[@]}" examples/quickstart; do
  (cd "$p" && uv export --frozen --no-hashes --all-groups --all-extras --no-emit-project \
    | grep -vE '^\s*#|^-e |linkhash|^\s*$|@ (file|git)' > "$scratch/audit.txt" \
    && uvx pip-audit@2.10.1 -r "$scratch/audit.txt" --no-deps --disable-pip --progress-spinner off)
done

step "tests"
(cd packages/linkhash && uv run --locked pytest -q --cov --cov-report=term)
(cd packages/linkhash-provo && uv run --locked --group x402 --group rails --group ap2 pytest -q --cov --cov-report=term)
(cd packages/linkhash-provo-sdk-check && uv run --locked pytest -q --cov --cov-report=term)
uv run --locked --project packages/linkhash-provo pytest -q tests

step "the quickstart, as a reader runs it: a fresh copy of its folder, paid twice, then verified"
mkdir -p "$scratch/examples/quickstart" && ln -s "$PWD/packages" "$scratch/packages"  # its lock's ../../packages
git ls-files examples/quickstart | while read -r f; do cp "$f" "$scratch/$f"; done
(cd "$scratch/examples/quickstart" \
  && uv run --locked -q python first_receipt.py && uv run --locked -q python first_receipt.py \
  && uv run --locked -q provo verify receipts.jsonl --receipt-signer-key agent.pub)

step "every check passed"

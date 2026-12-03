#!/usr/bin/env bash
# Kept so older notes that cite ./scripts/ci-local.sh still work. The gates live in
# zcad.local_ci (see designs/local-ci.md); arguments pass through, for example
#   ./scripts/ci-local.sh --output-parent ~/Downloads/zcad-ci-reports
set -euo pipefail

product_root="$(
  cd "$(dirname "${BASH_SOURCE[0]}")/.." &&
  pwd
)"

if [[ ! -x "$product_root/.venv/bin/python" ]]; then
  printf 'Virtual environment missing: %s/.venv; run scripts/bootstrap-dev.sh\n' \
    "$product_root" >&2
  exit 1
fi

exec "$product_root/.venv/bin/python" -m zcad.local_ci "$@"

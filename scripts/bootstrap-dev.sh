#!/usr/bin/env bash
set -euo pipefail

repository_root="$(
  cd "$(dirname "${BASH_SOURCE[0]}")/.." &&
  pwd
)"

core_root="${ZCAD_CORE_ROOT:-$repository_root/../zcad-core}"
venv_root="${VIRTUAL_ENV:-$repository_root/.venv}"
constraints="$core_root/constraints.txt"

if [[ ! -f "$core_root/pyproject.toml" ]]; then
  printf 'zcad-core was not found at: %s\n' "$core_root" >&2
  printf 'Clone https://github.com/zacharymplace/zcad-core beside this repository,\n' >&2
  printf 'or set ZCAD_CORE_ROOT to its path.\n' >&2
  exit 1
fi

if [[ ! -f "$constraints" ]]; then
  printf 'zcad-core has no constraints.txt at: %s\n' "$constraints" >&2
  exit 1
fi

# A venv made by uv has no pip, so use uv when it is installed and pip otherwise.
if command -v uv >/dev/null 2>&1; then
  [[ -x "$venv_root/bin/python" ]] || uv venv "$venv_root"
  install() { uv pip install --python "$venv_root/bin/python" "$@"; }
else
  [[ -x "$venv_root/bin/python" ]] || python3 -m venv "$venv_root"
  "$venv_root/bin/python" -m pip install --upgrade pip
  install() { "$venv_root/bin/python" -m pip install "$@"; }
fi

# Both packages in one install, against the versions zcad-core is tested with. Its
# docs extra is included because the local runner runs zcad-core's tests in this
# environment, and its dependency-lock tests expect that extra to be present.
install -c "$constraints" -e "$core_root[dev,docs]" -e "$repository_root[dev]"

"$venv_root/bin/python" - "$repository_root" "$core_root" <<'PY'
import sys
from importlib.metadata import distribution
import zcad
import zcad_core
from zcad.package_boundary import editable_checkout_problem, problems

checks = problems()
for dist, module, expected, package in (
    ("zcad", zcad, sys.argv[1], "zcad"),
    ("zcad-core", zcad_core, sys.argv[2], "zcad_core"),
):
    problem = editable_checkout_problem(distribution(dist), module, expected, package)
    if problem:
        checks.append(problem)
if checks:
    for check in checks:
        print(check, file=sys.stderr)
    raise SystemExit(1)
print("zcad:", zcad.__file__)
print("zcad_core:", zcad_core.__file__)
PY

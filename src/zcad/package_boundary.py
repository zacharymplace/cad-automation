"""Check the contract between cad-automation (zcad) and zcad-core.

- zcad declares zcad-core as a local file:// dependency. A file:// reference
  cannot carry a version range (PEP 508), so the installed core is checked
  instead: it must be 0.10.0 or later, the first release with
  zcad_core.validation.design_report.
- zcad-core never imports zcad (docs/architecture.md).

Exit 0 when both hold, 1 with the reasons otherwise.
"""

import ast
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

MINIMUM_CORE = (0, 10)


def declared_core_reference(requirements):
    return any(
        requirement.replace(" ", "").startswith("zcad-core@file:")
        for requirement in requirements
    )


def core_version_ok(version):
    try:
        return tuple(int(part) for part in version.split(".")[:2]) >= MINIMUM_CORE
    except ValueError:
        return False


def zcad_imports(source_root):
    """(file, line) of every import of zcad in a source tree; zcad_core is fine."""
    found = []
    for path in sorted(Path(source_root).rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as error:
            found.append((path, error.lineno or 0, "unparseable"))
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name == "zcad" or name.startswith("zcad."):
                    found.append((path, node.lineno, name))
    return found


def problems():
    found = []
    try:
        product = distribution("zcad")
        core = distribution("zcad-core")
    except PackageNotFoundError as error:
        return [f"{error.name} is not installed; run scripts/bootstrap-dev.sh"]

    if not declared_core_reference(product.requires or []):
        found.append(
            "cad-automation does not declare zcad-core as a local file:// dependency"
        )
    if not core_version_ok(core.version):
        found.append(
            f"zcad-core {core.version} is too old; cad-automation needs "
            f"{'.'.join(map(str, MINIMUM_CORE))}.0 or later"
        )

    import zcad_core

    core_source = Path(zcad_core.__file__).resolve().parent
    for path, line, name in zcad_imports(core_source):
        found.append(f"zcad-core imports {name} at {path}:{line}")
    return found


def main():
    import zcad_core

    import zcad

    print("zcad:", distribution("zcad").version, zcad.__file__)
    print("zcad-core:", distribution("zcad-core").version, zcad_core.__file__)
    found = problems()
    for problem in found:
        print(problem, file=sys.stderr)
    print("Package boundary:", "FAIL" if found else "PASS")
    raise SystemExit(1 if found else 0)


if __name__ == "__main__":
    main()

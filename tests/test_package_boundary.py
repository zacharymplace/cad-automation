"""The zcad / zcad-core contract: a file:// core reference, a new enough core,
and no zcad imports inside the core."""

from zcad import package_boundary
from zcad.package_boundary import core_version_ok, declared_core_reference, zcad_imports


def test_file_reference_is_required():
    assert declared_core_reference(["zcad-core @ file:///somewhere/zcad-core"])
    assert not declared_core_reference(["zcad-core>=0.10"])
    assert not declared_core_reference(["cadquery>=2.8,<3"])


def test_core_version_floor():
    assert core_version_ok("0.10.0")
    assert core_version_ok("1.2")
    assert not core_version_ok("0.9.7")
    assert not core_version_ok("dev")


def test_zcad_imports_are_found_but_zcad_core_is_not(tmp_path):
    (tmp_path / "ok.py").write_text("import zcad_core\nfrom zcad_core.x import y\n")
    (tmp_path / "bad.py").write_text("import os\nfrom zcad.cli import main\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "worse.py").write_text("import zcad\nfrom . import zcad\n")
    found = {(path.name, line, name) for path, line, name in zcad_imports(tmp_path)}
    assert found == {("bad.py", 2, "zcad.cli"), ("worse.py", 1, "zcad")}


def test_installed_packages_meet_the_contract():
    assert package_boundary.problems() == []

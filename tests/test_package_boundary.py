"""The zcad / zcad-core contract: a portable minimum core requirement,
a new enough core, and no zcad imports inside the core."""

from zcad import package_boundary
from zcad.package_boundary import (
    core_version_ok,
    declared_core_requirement,
    zcad_imports,
)


def test_portable_version_requirement_is_required():
    assert declared_core_requirement(["zcad-core>=0.10.0"])
    assert not declared_core_requirement(["zcad-core @ file:///somewhere/zcad-core"])
    assert not declared_core_requirement(["zcad-core>=0.9.7"])
    assert not declared_core_requirement(["zcad-core"])
    assert not declared_core_requirement(["cadquery>=2.8,<3"])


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


def test_editable_source_binding_rejects_wrong_checkout_and_noneditable(tmp_path):
    import json
    from types import SimpleNamespace

    from zcad.package_boundary import editable_checkout_problem

    root = tmp_path / "chosen-core"
    other = tmp_path / "other-core"
    module = SimpleNamespace(__file__=str(root / "src/zcad_core/__init__.py"))

    def dist(path, editable=True):
        return SimpleNamespace(
            read_text=lambda _: json.dumps(
                {"url": path.as_uri(), "dir_info": {"editable": editable}}
            )
        )

    assert editable_checkout_problem(dist(root), module, root, "zcad_core") is None
    assert editable_checkout_problem(dist(other), module, root, "zcad_core")
    assert editable_checkout_problem(dist(root, False), module, root, "zcad_core")
    assert editable_checkout_problem(
        dist(root),
        SimpleNamespace(__file__=str(other / "src/zcad_core/__init__.py")),
        root,
        "zcad_core",
    )
    assert editable_checkout_problem(
        SimpleNamespace(read_text=lambda _: None), module, root, "zcad_core"
    )

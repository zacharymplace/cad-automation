"""Opt-in lineage integration tests using the separately frozen VLL runtime."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from zcad.generators import pixel_garden_assembly as garden
from zcad.generators.garden_lineage import LINEAGE_FILES, verify_runtime

DOC = "c60d69a9-ec90-45b0-9203-b3551f4eb907"


def write_layout(tmp_path, name, pattern):
    path = tmp_path / (name + ".json")
    path.write_text(json.dumps({"pattern": pattern}))
    return path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def runtime():
    env = os.environ.get("VLL_LINEAGE_RUNTIME")
    if not env:
        pytest.skip("Set VLL_LINEAGE_RUNTIME to extracted frozen VLL-001.2")
    return verify_runtime(Path(env))


def test_default_artifact_inventory_unchanged(tmp_path):
    src = write_layout(tmp_path, "base", ["X"])
    out = tmp_path / "native"
    report = garden.export_garden_assembly(src, out)
    assert set(report["artifacts"]) == {
        "assembly.step",
        "layout.json",
        "assembly-preview.svg",
        "assembly-steps.html",
    }
    assert not any((out / name).exists() for name in LINEAGE_FILES)


def test_partial_options_rejected_before_export(tmp_path):
    src = write_layout(tmp_path, "base", ["X"])
    out = tmp_path / "partial"
    with pytest.raises(ValueError, match="both"):
        garden.export_garden_assembly(src, out, lineage_document=DOC)
    assert not out.exists()


def test_bad_runtime_rejected_before_export(tmp_path):
    src = write_layout(tmp_path, "base", ["X"])
    out = tmp_path / "bad"
    root = tmp_path / "runtime"
    root.mkdir()
    (root / "cli.py").write_text("raise RuntimeError('must not execute')")
    with pytest.raises(ValueError, match="hash mismatch"):
        garden.export_garden_assembly(
            src, out, lineage_runtime=root, lineage_document=DOC
        )
    assert not out.exists()


def test_opt_in_revision_chain_and_bindings(tmp_path, runtime):
    src1 = write_layout(tmp_path, "one", ["X.", "XX"])
    src2 = write_layout(tmp_path, "two", ["XX", "XX"])
    out1, out2 = tmp_path / "r1", tmp_path / "r2"
    for src, out, parent in ((src1, out1, None), (src2, out2, out1)):
        report = garden.export_garden_assembly(
            src,
            out,
            lineage_runtime=runtime,
            lineage_document=DOC,
            lineage_parent=parent,
        )
        assert set(LINEAGE_FILES) <= set(report["artifacts"])
        assert all(sha(out / n) == h for n, h in report["artifacts"].items())
        receipt = json.loads((out / "lineage-receipt.json").read_text())
        assert receipt["source_svg_sha256"] == sha(out / "assembly-preview.svg")
        assert receipt["lineage_svg_sha256"] == sha(out / "lineage-artifact.svg")
        assert receipt["lineage_manifest_sha256"] == sha(out / "lineage-manifest.json")
    a = json.loads((out1 / "lineage-manifest.json").read_text())
    b = json.loads((out2 / "lineage-manifest.json").read_text())
    assert a["revision"] == 1 and b["revision"] == 2
    assert all(b["active"][key] == val for key, val in a["active"].items())
    assert set(b["active"]) > set(a["active"])


def test_parent_tampering_fail_closed(tmp_path, runtime):
    src = write_layout(tmp_path, "base", ["X"])
    parent, out = tmp_path / "parent", tmp_path / "child"
    garden.export_garden_assembly(
        src, parent, lineage_runtime=runtime, lineage_document=DOC
    )
    path = parent / "lineage-artifact.svg"
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="Parent artifact hash mismatch"):
        garden.export_garden_assembly(
            src,
            out,
            lineage_runtime=runtime,
            lineage_document=DOC,
            lineage_parent=parent,
        )
    assert not out.exists()


def test_bad_document_and_existing_output_not_mutated(tmp_path, runtime):
    src = write_layout(tmp_path, "base", ["X"])
    out = tmp_path / "bad-document"
    with pytest.raises(ValueError, match="Frozen VLL export rejected"):
        garden.export_garden_assembly(
            src, out, lineage_runtime=runtime, lineage_document="invalid"
        )
    assert not out.exists()
    existing = tmp_path / "existing"
    existing.mkdir()
    preserved = existing / "sentinel"
    preserved.write_text("preserved")
    with pytest.raises(FileExistsError):
        garden.export_garden_assembly(
            src, existing, lineage_runtime=runtime, lineage_document=DOC
        )
    assert preserved.read_text() == "preserved"

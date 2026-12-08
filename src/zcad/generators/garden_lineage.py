"""Opt-in VLL companion export; native garden output stays unchanged."""

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


NS = "{http://www.w3.org/2000/svg}"


def f(x):
    v = float(x)
    require(math.isfinite(v), "Nonfinite geometry")
    return format(v, ".15g")


def path_line(e):
    return f"M{f(e.get('x1'))} {f(e.get('y1'))} L{f(e.get('x2'))} {f(e.get('y2'))}"


def path_polygon(e):
    vals = [f(x) for x in re.split(r"[,\s]+", e.get("points").strip())]
    require(len(vals) >= 6 and len(vals) % 2 == 0, "Malformed polygon")
    return (
        "M"
        + " ".join(vals[:2])
        + " "
        + " ".join("L" + " ".join(vals[i : i + 2]) for i in range(2, len(vals), 2))
        + " Z"
    )


def path_rect(e):
    x, y, w, h = [float(e.get(k)) for k in ("x", "y", "width", "height")]
    rx = float(e.get("rx", "0"))
    ry = float(e.get("ry", str(rx)))
    require(0 <= rx <= w / 2 and 0 <= ry <= h / 2 and w > 0 and h > 0, "Bad rectangle")
    if rx == 0 or ry == 0:
        return (
            f"M{f(x)} {f(y)} L{f(x + w)} {f(y)} "
            f"L{f(x + w)} {f(y + h)} L{f(x)} {f(y + h)} Z"
        )
    return (
        f"M{f(x + rx)} {f(y)} L{f(x + w - rx)} {f(y)} "
        f"A{f(rx)} {f(ry)} 0 0 1 {f(x + w)} {f(y + ry)} "
        f"L{f(x + w)} {f(y + h - ry)} "
        f"A{f(rx)} {f(ry)} 0 0 1 {f(x + w - rx)} {f(y + h)} "
        f"L{f(x + rx)} {f(y + h)} "
        f"A{f(rx)} {f(ry)} 0 0 1 {f(x)} {f(y + h - ry)} "
        f"L{f(x)} {f(y + ry)} "
        f"A{f(rx)} {f(ry)} 0 0 1 {f(x + rx)} {f(y)} Z"
    )


def projection(svg, report, document_id):
    r = ET.fromstring(svg)
    require(r.tag == NS + "svg", "Not SVG")
    features = []
    mapping = []
    seen = set()

    def add(key, d, locator, transform=None):
        require(key not in seen, "Duplicate producer identity " + key)
        seen.add(key)
        data = {"key": key, "d": d}
        if transform:
            data["transform"] = transform
        features.append(data)
        mapping.append({"key": key, "producer_locator": locator})

    modules = {i["name"] for i in report["instances"]}
    actuals = set()
    for g in r.findall(NS + "g"):
        name = g.get("data-module")
        require(
            name in modules and name not in actuals,
            "Unexpected or duplicate module identity",
        )
        actuals.add(name)
        b = g.findall(NS + "rect")
        require(len(b) == 1, "Module body ambiguous")
        add("body:" + name, path_rect(b[0]), {"module": name, "element": "rect"})
        sides = set()
        for c in g.findall(NS + "g"):
            side = c.get("data-side")
            require(
                side in ("+X", "+Y", "-X", "-Y") and side not in sides,
                "Invalid connector identity",
            )
            sides.add(side)
            poly = c.findall(NS + "polygon")
            require(len(poly) == 1, "Connector polygon ambiguous")
            add(
                "connector:" + name + ":" + side.replace("+", "p").replace("-", "n"),
                path_polygon(poly[0]),
                {"module": name, "side": side, "element": "polygon"},
                c.get("transform"),
            )
        require(sides == {"+X", "+Y", "-X", "-Y"}, "Connector inventory mismatch")
    require(actuals == modules, "Producer report/module mismatch")
    expected = {(x["male"], x["female"], x["axis"]) for x in report["connections"]}
    actual = set()
    for e in r.findall(NS + "line"):
        triple = (e.get("data-male"), e.get("data-female"), e.get("data-connection"))
        require(triple in expected and triple not in actual, "Unexpected link identity")
        actual.add(triple)
        add(
            "link:" + ":".join(triple),
            path_line(e),
            {
                "male": triple[0],
                "female": triple[1],
                "axis": triple[2],
                "element": "line",
            },
        )
    require(actual == expected, "Connection inventory mismatch")
    return {
        "document_id": document_id,
        "viewBox": r.get("viewBox"),
        "features": features,
    }, {
        "source_svg_sha256": digest(svg),
        "projection_count": len(features),
        "bindings": mapping,
        "scope": (
            "schematic body outlines, four connector polygons per cell and links only; "
            "background, labels, paint, exposed markers and 3D features excluded"
        ),
    }


# Frozen VLL-001.2 contract runtime; no unverified helper is executed.
RUNTIME_HASHES = {
    "cli.py": "f84f84f260ae3ad1ae6e5f865a39d9e35fe685edf0510e96ddd2d9d88e12b149",
    "contract.py": "d7b553a53beda3f9b315f081ba417fa6fc3fc279863011b997d5156a8b334b4e",
    "engine/compare.js": (
        "e859e9724c6329660cb9c7b07f3488127b09ec3424df9e66637dd50d3ef32939"
    ),
    "engine/lineage.js": (
        "64ffbe5058b6cbbabb96af0f21dbf6e371efa4e23dd77158720714ab9cc266b2"
    ),
    "engine/node_adapter.js": (
        "76b722c198b8e8220de94ba529098ac815165412e010da7e3f7283da120ec17a"
    ),
    "engine/xml_adapter.py": (
        "5f9f80be14001eb0a39bca058bb263b9d5a2ca68baec03878376ae307abf259e"
    ),
}
LINEAGE_FILES = (
    "lineage-artifact.svg",
    "lineage-manifest.json",
    "lineage-spec.json",
    "lineage-receipt.json",
)


def verify_runtime(runtime: Path) -> Path:
    runtime = runtime.resolve()
    for name, expected in RUNTIME_HASHES.items():
        file = runtime / name
        require(file.is_file(), f"Missing frozen VLL runtime file: {name}")
        require(
            digest(file.read_bytes()) == expected, f"VLL runtime hash mismatch: {name}"
        )
    return runtime


def validate_parent(parent: Path) -> None:
    report = json.loads((parent / "report.json").read_text())
    for name in ("assembly-preview.svg", *LINEAGE_FILES):
        require(
            digest((parent / name).read_bytes()) == report["artifacts"].get(name),
            f"Parent artifact hash mismatch: {name}",
        )
    receipt = json.loads((parent / "lineage-receipt.json").read_text())
    require(
        receipt["source_svg_sha256"]
        == digest((parent / "assembly-preview.svg").read_bytes()),
        "Parent source SVG binding mismatch",
    )


def write_lineage(
    stage: Path,
    report: dict,
    runtime: Path,
    document_id: str,
    parent: Path | None = None,
) -> tuple[Path, ...]:
    """Run the frozen contract in a staging directory; keep flat artifacts."""
    runtime = verify_runtime(runtime)
    if parent is not None:
        validate_parent(parent)
    source = (stage / "assembly-preview.svg").read_bytes()
    spec, receipt = projection(source, report, document_id)
    spec_path = stage / "lineage-spec.json"
    spec_path.write_text(json.dumps(spec, indent=2) + "\n")
    with tempfile.TemporaryDirectory(prefix=".vll-", dir=stage) as temp:
        work = Path(temp)
        out = work / "bundle"
        # Execute only a locally hash-verified copy, not code in a parent export.
        tool = work / "runtime"
        for name in RUNTIME_HASHES:
            dest = tool / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(runtime / name, dest)
        verify_runtime(tool)
        command = [
            sys.executable,
            str(tool / "cli.py"),
            "export",
            str(spec_path),
            str(out),
        ]
        if parent is not None:
            prior = work / "parent"
            prior.mkdir()
            shutil.copyfile(parent / "lineage-artifact.svg", prior / "artifact.svg")
            shutil.copyfile(parent / "lineage-manifest.json", prior / "manifest.json")
            command += ["--parent", str(prior)]
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "PYTHON": sys.executable},
            check=False,
        )
        require(
            proc.returncode == 0,
            f"Frozen VLL export rejected: {proc.stdout.strip() or proc.stderr.strip()}",
        )
        shutil.copyfile(out / "artifact.svg", stage / "lineage-artifact.svg")
        shutil.copyfile(out / "manifest.json", stage / "lineage-manifest.json")
    receipt.update(
        {
            "runtime": "VLL-001.2",
            "runtime_hashes": RUNTIME_HASHES,
            "lineage_svg_sha256": digest((stage / "lineage-artifact.svg").read_bytes()),
            "lineage_manifest_sha256": digest(
                (stage / "lineage-manifest.json").read_bytes()
            ),
        }
    )
    (stage / "lineage-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return tuple(stage / name for name in LINEAGE_FILES)

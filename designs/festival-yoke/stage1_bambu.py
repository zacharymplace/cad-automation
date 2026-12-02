"""Stage 1 fit pack, ready to print on a Bambu Lab printer: orient the six parts, then slice them into three
print files (TPU skins, PETG parts, clear PETG cover) with Bambu Studio's command line.

Run after flatpack.py, module.py and power.py have written the STLs:
    uv run --no-project --with trimesh --with numpy --with scipy --with networkx python stage1_bambu.py

Output in out/<size>/stage1/: oriented STLs (oriented/), the three sliced projects (*.gcode.3mf: open in Bambu Studio
and send, or print from the SD card), and slicer logs. Set BAMBU_MACHINE, BAMBU_PROCESS, BAMBU_TPU, BAMBU_PETG or
BAMBU_PLATE to use other system presets; the defaults are an A1 with a 0.4 mm nozzle on the textured PEI plate.
Needs Bambu Studio 2.x installed in /Applications (or BAMBU_STUDIO pointing at its binary).
"""
import json
import math
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parent
SIZE = os.environ.get("FESTIVAL_YOKE_SIZE") or tomllib.loads((ROOT / "config.toml").read_text())["size"]
SRC = ROOT / "out" / SIZE
DST = SRC / "stage1"
STUDIO = Path(os.environ.get("BAMBU_STUDIO", "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"))
PROFILES = Path.home() / "Library/Application Support/BambuStudio/system/BBL"
MACHINE = os.environ.get("BAMBU_MACHINE", "Bambu Lab A1 0.4 nozzle")
PROCESS = os.environ.get("BAMBU_PROCESS", "0.20mm Standard @BBL A1")
TPU = os.environ.get("BAMBU_TPU", "Generic TPU @BBL A1")
PETG = os.environ.get("BAMBU_PETG", "Generic PETG @BBL A1")
PLATE = os.environ.get("BAMBU_PLATE", "Textured PEI Plate")
BED = 256.0

# How each part goes on the bed. "search" picks the lowest-overhang face (the bar and lip are modelled tilted, as they
# sit on the collar, so none of their flat faces is axis-aligned); "as is" keeps the modelled orientation, which is
# already right for the flat skins, and is required for the clip (its strength checks assume that layer direction).
# The cover stays as modelled: the search stands it 105 mm tall on a thin edge, which tips over.
PARTS = {
    "flat_skin_fr": "as is",
    "flat_skin_br": "as is",
    "hoop_lip_right": "search",
    "hoop_bar_cup": "search",
    "module_clip_coupon": "as is",
    "diffuser_fitted_fr": "as is",
}

# One print file per material. Process changes on top of the system preset follow PRINT_PLAN.md.
JOBS = {
    "stage1_A_tpu_skins": dict(parts=["flat_skin_fr", "flat_skin_br"], filament=TPU, process=dict(
        wall_loops="5", sparse_infill_density="0%", enable_support="0", brim_type="no_brim")),
    # The bar's 30 mm flange hangs out past the bar on both sides when the cap is on the bed, so it needs supports;
    # they touch only the flange's top, and the glue face (on top) prints clean. A brim helps the bar's narrow cap.
    "stage1_B_petg_parts": dict(parts=["hoop_lip_right", "hoop_bar_cup", "module_clip_coupon"], filament=PETG,
                                spots={"hoop_lip_right": (25, 22), "hoop_bar_cup": (135, 40), "module_clip_coupon": (140, 120)},
                                process=dict(wall_loops="3", sparse_infill_density="20%", sparse_infill_pattern="gyroid",
                                             enable_support="1", support_type="tree(auto)", support_top_z_distance="0.2",
                                             brim_type="outer_only", brim_width="5")),
    "stage1_C_clear_cover": dict(parts=["diffuser_fitted_fr"], filament=PETG, process=dict(
        wall_loops="3", sparse_infill_density="100%", sparse_infill_pattern="zig-zag", enable_support="1",
        support_type="tree(auto)", support_top_z_distance="0.2", brim_type="auto_brim")),
}
COS45 = math.cos(math.radians(45))


def overhang(m: trimesh.Trimesh, R: np.ndarray) -> tuple[float, float]:
    """(area steeper than 45 degrees that is not on the bed, area flat on the bed), in mm2, after rotating by R."""
    v = m.vertices @ R.T
    v[:, 2] -= v[:, 2].min()
    f = v[m.faces]
    n = np.cross(f[:, 1] - f[:, 0], f[:, 2] - f[:, 0])
    a = np.linalg.norm(n, axis=1) / 2
    nz = n[:, 2] / (np.linalg.norm(n, axis=1) + 1e-12)
    low = f[:, :, 2].min(axis=1)
    return float(a[(nz < -COS45) & (low > 0.3)].sum()), float(a[(nz < -0.995) & (low <= 0.3)].sum())


def face_down(n: np.ndarray) -> np.ndarray:
    """Rotation taking the unit vector n to -z."""
    n = n / np.linalg.norm(n)
    t = np.array([0.0, 0.0, -1.0])
    v, c = np.cross(n, t), float(n @ t)
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3) if c > 0 else np.diag([1.0, -1.0, -1.0])
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx / (1 + c)


def orient(m: trimesh.Trimesh, how: str) -> tuple[trimesh.Trimesh, float, float]:
    R = np.eye(3)
    if how == "search":
        cands = [m.convex_hull.facets_normal[i] for i in np.argsort(-m.convex_hull.facets_area)[:40]]
        cands += [m.facets_normal[i] for i in np.argsort(-m.facets_area)[:40]]
        scored = [(overhang(m, face_down(c)), face_down(c)) for c in cands]
        scored = [s for s in scored if s[0][1] >= 150]           # needs a real face on the bed
        R = min(scored, key=lambda s: (round(s[0][0]), -s[0][1]))[1]
    T = np.eye(4)
    T[:3, :3] = R
    o = m.copy()
    o.apply_transform(T)
    # turn about z for the smallest footprint
    turns = [trimesh.transformations.rotation_matrix(math.radians(d), [0, 0, 1]) for d in range(0, 180, 3)]
    o.apply_transform(min(turns, key=lambda Rz: np.prod(o.copy().apply_transform(Rz).extents[:2])))
    o.apply_translation(-o.bounds[0])
    over, contact = overhang(o, np.eye(3))
    return o, over, contact


def resolve(kind: str, name: str) -> dict:
    """A Bambu system preset with its inherits chain merged in, as the command line needs."""
    hits = [PROFILES / kind / f"{name}.json"] + sorted((PROFILES / kind).rglob(f"{name}.json"))
    path = next((p for p in hits if p.exists()), None)
    if path is None:
        sys.exit(f"no Bambu {kind} preset named {name!r} in {PROFILES / kind}")
    d = json.loads(path.read_text())
    if d.get("inherits"):
        d = {**resolve(kind, d["inherits"]), **d}
    return d


def preset(kind: str, name: str, out: Path, **changes) -> Path:
    d = resolve(kind, name)
    d.update(changes)
    d.pop("inherits", None)
    if changes:
        d["from"] = "User"
    out.write_text(json.dumps(d, indent=1))
    return out


def gcode_extent(gcode: str) -> tuple[float, float, float, float]:
    """X and Y range of the extruding moves."""
    xs, ys = [], []
    for line in gcode.splitlines():
        if line.startswith("G1") and " E" in line:
            for w in line.split():
                if w[0] == "X":
                    xs.append(float(w[1:]))
                elif w[0] == "Y":
                    ys.append(float(w[1:]))
    return min(xs), max(xs), min(ys), max(ys)


def main():
    if not STUDIO.exists():
        sys.exit(f"Bambu Studio not found at {STUDIO}; set BAMBU_STUDIO")
    (DST / "oriented").mkdir(parents=True, exist_ok=True)
    (DST / "logs").mkdir(exist_ok=True)
    print(f"size {SIZE}: orienting the Stage 1 parts")
    for name, how in PARTS.items():
        src = SRC / f"{name}.stl"
        if not src.exists():
            sys.exit(f"missing {src}: run flatpack.py, module.py and power.py first")
        o, over, contact = orient(trimesh.load(src), how)
        o.export(DST / "oriented" / f"{name}.stl")
        e = o.extents
        print(f"  {name:<20} {how:<7} {e[0]:5.0f} x {e[1]:5.0f} x {e[2]:4.0f} mm  overhang {over:5.0f} mm2  on bed {contact:6.0f} mm2")

    machine = preset("machine", MACHINE, DST / "logs" / "machine.json")
    print(f"slicing for {MACHINE}, {PROCESS}, {PLATE}")
    for job, spec in JOBS.items():
        proc = preset("process", PROCESS, DST / "logs" / f"{job}_process.json", curr_bed_type=PLATE, **spec["process"])
        fil = preset("filament", spec["filament"], DST / "logs" / f"{job}_filament.json")
        files = []
        for part in spec["parts"]:
            p = DST / "oriented" / f"{part}.stl"
            if "spots" in spec:                     # fixed places: the auto-arrange splits this set over two plates
                m = trimesh.load(p)
                x, y = spec["spots"][part]
                m.apply_translation([x - m.bounds[0][0], y - m.bounds[0][1], -m.bounds[0][2]])
                p = DST / "logs" / f"{job}_{part}.stl"
                m.export(p)
            files.append(str(p))
        arrange = "0" if "spots" in spec else "1"
        out3mf = DST / f"{job}.gcode.3mf"
        out3mf.unlink(missing_ok=True)
        cmd = [str(STUDIO), "--debug", "2", "--orient", "0", "--arrange", arrange, "--ensure-on-bed",
               "--load-settings", f"{machine};{proc}", "--load-filaments", str(fil), "--slice", "0",
               "--outputdir", str(DST), "--export-3mf", out3mf.name, *files]
        log = DST / "logs" / f"{job}.log"
        with log.open("w") as fh:
            rc = subprocess.run(cmd, cwd=DST, stdout=fh, stderr=subprocess.STDOUT).returncode
        result = json.loads((DST / "result.json").read_text()) if (DST / "result.json").exists() else {}
        (DST / "result.json").replace(DST / "logs" / f"{job}.result.json") if result else None
        if rc != 0 or result.get("return_code") != 0:
            sys.exit(f"{job}: slicing failed ({result.get('error_string', rc)}); see {log}")
        for plate in result["sliced_plates"]:
            g = DST / f"plate_{plate['id']}.gcode"
            x0, x1, y0, y1 = gcode_extent(g.read_text())
            if x0 < 0 or y0 < 0 or x1 > BED or y1 > BED:
                sys.exit(f"{job} plate {plate['id']}: extrusion outside the {BED:.0f} mm bed ({x0:.0f}-{x1:.0f}, {y0:.0f}-{y1:.0f})")
            t = plate.get("feature_type_times", {})
            support = sum(v for k, v in t.items() if "upport" in k) / 60
            grams = sum(f["total_used_g"] for f in plate["filaments"])
            print(f"  {out3mf.name:<32} plate {plate['id']}: {plate['main_predication'] / 3600:4.1f} h, {grams:5.1f} g, "
                  f"supports {support:3.0f} min of it, on the bed {x0:.0f}-{x1:.0f} x {y0:.0f}-{y1:.0f} mm")
        for g in DST.glob("plate_*.gcode"):
            g.unlink()                              # the G-code is inside the .gcode.3mf


if __name__ == "__main__":
    main()

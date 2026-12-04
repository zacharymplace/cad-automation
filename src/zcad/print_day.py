"""Build the print-day page: every open physical-fit trial, sliced and ready.

zcad-core's open calibration coupons (evidence/coupons/<id> in the zcad-core
checkout, built for the same printer, sliced, trial not yet measured) join
the page as coupons: their checks pass or fail, their measurements take a
caliper reading each, and their answers go back through zcad-core's own
scripts/record-print-day.py (zcad record-trial writes the files it reads).

A trial is a folder under trials/ with a trial.md whose Decision section
still reads "Pending". Its Source evidence names what to print: a catalog
design (designs/<name>.json), which is exported and sliced as zcad
slice-catalog does, or an evidence package (evidence/<id>, with
package.json), whose frozen STL files are sliced as they are. Each part is
sliced on a plate of its own for the printer given.

The page lists the plates in print order (coupons first, then shortest
first, optional prints last, and a print whose notes name an "after"
following that print) with each one's time, filament, supports and G-code,
and a checklist per trial built from its Required observations and Allowed
outcomes. Answers are kept in the browser and downloaded as JSON.

What a person knows that no record does goes in print-notes.json beside the
trial (every field optional): {"watch": [..], "have": [..], "optional":
false, "after": "<trial folder>"}. Mirrors zcad-core's print-day design
(docs/roadmaps/print-day-pages.md), for this repository's trials.

Writes <output>/print-day.json, <output>/index.html (the data inlined, so it
opens from disk) and each trial's exports and slices. An earlier print-day
output is replaced; a folder holding anything else is refused.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

import cadquery as cq
from zcad_core.features.calibration_coupon import CHECKS as COUPON_CHECKS
from zcad_core.printing.bambu import slice_models

from zcad.slice_catalog import slice_design, slice_part, sliced_entry, solid, too_big

PRINT_DAY_SCHEMA_VERSION = "1.0"
PAGE_TEMPLATE = Path(__file__).with_name("print_day_page.html")
DATA_MARKER = "/*PRINT_DAY_DATA*/null"
NOTE_FIELDS = {"watch": list, "have": list, "optional": bool, "after": str}
# A coupon's own checks must be answered; its tongues may be left untested.
REQUIRED_COUPON_CHECKS = frozenset(name for name, _ in COUPON_CHECKS)


def sections(markdown):
    """A trial.md's title and its ## sections, each as a list of lines."""
    title, current, found = None, None, {}
    for line in markdown.splitlines():
        if line.startswith("# ") and title is None:
            title = line[2:].strip()
        elif line.startswith("## "):
            current = line[3:].strip().lower()
            found[current] = []
        elif current is not None:
            found[current].append(line.rstrip())
    return title, found


def bullets(lines):
    return [line[2:].strip() for line in lines if line.startswith("- ")]


def prose(lines):
    """A section's paragraphs, each re-joined onto one line."""
    paragraphs, current = [], []
    for line in lines:
        if line.strip() and not line.startswith("- "):
            current.append(line.strip())
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def read_trial(folder):
    """A trial folder's record, from its trial.md."""
    title, found = sections((folder / "trial.md").read_text(encoding="utf-8"))
    decision = prose(found.get("decision", []))
    return {
        "title": title or folder.name,
        "purpose": " ".join(prose(found.get("purpose", []))),
        "sources": bullets(found.get("source evidence", [])),
        "observations": bullets(found.get("required observations", [])),
        "outcomes": bullets(found.get("decision", [])),
        "decision": decision[0] if decision else "",
        "open": bool(decision) and decision[0].lower().startswith("pending"),
        "boundary": prose(found.get("boundary", [])),
    }


def read_notes(folder):
    """print-notes.json beside a trial, checked field by field, or None."""
    path = folder / "print-notes.json"
    if not path.is_file():
        return None
    notes = json.loads(path.read_text(encoding="utf-8"))
    unknown = sorted(set(notes) - set(NOTE_FIELDS))
    if unknown:
        raise ValueError(f"{path}: unknown field(s) {', '.join(unknown)}")
    for field, expected in NOTE_FIELDS.items():
        if field in notes and not isinstance(notes[field], expected):
            raise ValueError(f"{path}: {field} must be a {expected.__name__}")
    return {
        "watch": notes.get("watch", []),
        "have": notes.get("have", []),
        "optional": notes.get("optional", False),
        "after": notes.get("after"),
    }


def source_of(trial, repository_root):
    """What a trial prints: ("design", path) or ("package", path), or None."""
    for source in trial["sources"]:
        name = source.split()[0]
        if re.fullmatch(r"designs/.+\.json", name):
            path = repository_root / name
            if path.is_file():
                return "design", path
        package = repository_root / "evidence" / name / "package.json"
        if package.is_file():
            return "package", package.parent
    return None


def slice_package(package, folder, *, printer_profile, slicer_profile_path, slicer):
    """Slice an evidence package's frozen STL files, judging each part's bed
    contact from its STEP file."""
    manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
    root = package.parents[1]
    parts = {
        part["role"]: (root / part["stl"], root / part["step"])
        for part in manifest["representative_design"]["parts"]
    }
    shapes = {
        role: solid(cq.importers.importStep(str(step)))
        for role, (_, step) in parts.items()
    }
    over = too_big(shapes, printer_profile["build_volume_mm"])
    if over:
        return over
    return sliced_entry(
        {
            role: slice_part(
                role,
                shapes[role],
                stl,
                folder,
                printer_profile=printer_profile,
                slicer_profile_path=slicer_profile_path,
                summary_fields={"design_name": manifest["package_id"]},
                slicer=slicer,
            )
            for role, (stl, _) in parts.items()
        }
    )


def folder_name(item):
    return item["id"].rsplit("/", 1)[-1]


def print_order(prints):
    """Coupons first, then shortest first; optional prints after required
    ones; a print whose notes name an "after" follows the print it names."""
    ordered = sorted(
        prints,
        key=lambda item: (
            not item["coupon"],
            bool(item["notes"] and item["notes"]["optional"]),
            item["minutes"],
        ),
    )
    for item in [entry for entry in ordered if entry["notes"]]:
        after = item["notes"]["after"]
        if not after or after == folder_name(item):
            continue
        ordered.remove(item)
        names = [folder_name(entry) for entry in ordered]
        position = names.index(after) + 1 if after in names else len(ordered)
        ordered.insert(position, item)
    return ordered


def head_commit(repository_root):
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(repository_root), "rev-parse", "--short", "HEAD"],
            text=True,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "-C", str(repository_root), "status", "--porcelain"], text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return commit + ("-dirty" if dirty else "")


def prepare_output(output):
    """Clear an earlier print-day output; refuse a folder holding anything else."""
    if output.exists() and any(output.iterdir()):
        if not (output / "print-day.json").is_file():
            raise FileExistsError(
                f"{output} is not empty and holds no print-day.json; "
                "choose an empty folder or an earlier print-day output"
            )
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)


def core_evidence_root():
    """zcad-core's evidence/, beside the source of the installed zcad_core."""
    import zcad_core

    return Path(zcad_core.__file__).resolve().parents[2] / "evidence"


def open_coupons(evidence_root, output, printer_profile):
    """zcad-core calibration coupons whose trial is open and whose slice is
    ready: (prints, left_off). Their checks and measurements come from the
    open trial's observations.json and measurements.json, their figures from
    the coupon's slice-summary.json; the G-code is copied beside the page."""
    prints, left_off = [], []
    for record in sorted((evidence_root / "coupons").glob("*/coupon.json")):
        folder = record.parent
        coupon_id = f"zcad-core/coupons/{folder.name}"
        trial = folder / "trials" / "trial-001"
        if (trial / "calibration-coupon-trial.json").is_file():
            continue  # measured already: it has left print day
        coupon = json.loads(record.read_text(encoding="utf-8"))
        why = None
        if coupon.get("printer_profile_id") != printer_profile["profile_id"]:
            why = f"built for {coupon.get('printer_profile_id')}"
        elif not (trial / "measurements.json").is_file():
            why = "has no open trial"
        elif (
            not (folder / "slice" / "slice-summary.json").is_file()
            or not (folder / "slice" / "plate_1.gcode").is_file()
        ):
            why = "is not sliced"
        if why:
            left_off.append({"id": coupon_id, "why": why})
            continue
        summary = json.loads(
            (folder / "slice" / "slice-summary.json").read_text(encoding="utf-8")
        )
        gcode = output / f"coupon-{folder.name}" / "plate_1.gcode"
        gcode.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(folder / "slice" / "plate_1.gcode", gcode)
        support_seconds = sum(
            time
            for feature, time in summary["feature_type_times_seconds"].items()
            if "upport" in feature
        )
        checks = json.loads((trial / "observations.json").read_text(encoding="utf-8"))
        measurements = json.loads(
            (trial / "measurements.json").read_text(encoding="utf-8")
        )
        minutes = round(summary["estimated_print_time_seconds"] / 60)
        grams = round(summary["filament_used_g"], 1)
        prints.append(
            {
                "id": coupon_id,
                "kind": "coupon",
                "candidate_id": folder.name,
                "title": f"Calibration coupon {folder.name}",
                "purpose": (
                    "Measures how holes, pockets and slots print on this printer "
                    "and material, for zcad-core's compensation profile."
                ),
                "source": f"zcad-core evidence/coupons/{folder.name}",
                "coupon": True,
                "minutes": minutes,
                "filament_g": grams,
                "plates": [
                    {
                        "part": "coupon",
                        "size_mm": coupon["size_mm"],
                        "orientation": "as modelled",
                        "supports": summary["applied_settings"].get("enable_support")
                        == "1",
                        "minutes": minutes,
                        "support_minutes": round(support_seconds / 60),
                        "filament_g": grams,
                        "slicer_warning": summary.get("slicer_warning", ""),
                        "gcode": str(gcode.relative_to(output)),
                    }
                ],
                "checks": [
                    {
                        "name": name,
                        "guidance": entry.get("guidance", ""),
                        "skippable": name not in REQUIRED_COUPON_CHECKS,
                    }
                    for name, entry in checks.items()
                ],
                "measurements": [
                    {
                        "name": name,
                        "nominal_mm": entry["nominal_mm"],
                        "guidance": entry.get("guidance", ""),
                    }
                    for name, entry in measurements.items()
                ],
                "observations": [],
                "outcomes": ["measured", "fail"],
                "boundary": [
                    "Recorded with zcad-core's scripts/record-print-day.py; "
                    "zcad record-trial writes its answer files."
                ],
                "notes": None,
            }
        )
    return prints, left_off


def build_print_day(
    trials_root,
    output,
    *,
    repository_root,
    printer_profile,
    slicer_profile_path,
    read_design,
    generate_parts,
    export_parts,
    feature_validator,
    stl_feature_validator,
    slicer=slice_models,
    core_evidence=None,
):
    """Slice every open trial, add zcad-core's open calibration coupons from
    ``core_evidence`` when given, and return the print-day data."""
    slicer_profile = json.loads(slicer_profile_path.read_text(encoding="utf-8"))
    prints, left_off = [], []
    for folder in sorted(path for path in trials_root.iterdir() if path.is_dir()):
        if not (folder / "trial.md").is_file():
            continue
        trial_id = str(folder.relative_to(repository_root))
        trial = read_trial(folder)
        if not trial["open"]:
            left_off.append({"id": trial_id, "why": f"decided: {trial['decision']}"})
            continue
        source = source_of(trial, repository_root)
        if source is None:
            left_off.append(
                {
                    "id": trial_id,
                    "why": "names no catalog design or evidence package to print",
                }
            )
            continue
        kind, path = source
        target = output / folder.name
        print(f"Slicing {trial_id}…", file=sys.stderr, flush=True)
        try:
            if kind == "design":
                with redirect_stdout(sys.stderr):
                    design = read_design(path)
                    parts = generate_parts(design)
                entry = slice_design(
                    design,
                    parts,
                    target,
                    printer_profile=printer_profile,
                    slicer_profile_path=slicer_profile_path,
                    export_parts=export_parts,
                    feature_validator=feature_validator,
                    stl_feature_validator=stl_feature_validator,
                    repository_root=repository_root,
                    slicer=slicer,
                )
                coupon = "coupon" in design["type"]
            else:
                entry = slice_package(
                    path,
                    target,
                    printer_profile=printer_profile,
                    slicer_profile_path=slicer_profile_path,
                    slicer=slicer,
                )
                coupon = False
        except Exception as error:  # one trial failing must not stop the rest
            left_off.append({"id": trial_id, "why": f"{type(error).__name__}: {error}"})
            continue
        if entry["status"] != "SLICED":
            left_off.append(
                {
                    "id": trial_id,
                    "why": f"{entry['message']} than {printer_profile['name']}",
                }
            )
            continue
        prints.append(
            {
                "id": trial_id,
                "kind": "trial",
                "title": trial["title"],
                "purpose": trial["purpose"],
                "source": str(path.relative_to(repository_root)),
                "coupon": coupon,
                "minutes": entry["minutes"],
                "filament_g": entry["filament_g"],
                "plates": [
                    {
                        "part": name,
                        **plate,
                        "gcode": str((target / plate["gcode"]).relative_to(output)),
                    }
                    for name, plate in entry["parts"].items()
                ],
                "observations": trial["observations"],
                "outcomes": trial["outcomes"],
                "boundary": trial["boundary"],
                "notes": read_notes(folder),
            }
        )

    if core_evidence is not None and (core_evidence / "coupons").is_dir():
        coupons, coupons_left_off = open_coupons(core_evidence, output, printer_profile)
        prints.extend(coupons)
        left_off.extend(coupons_left_off)

    ordered = print_order(prints)
    return {
        "schema_version": PRINT_DAY_SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source_commit": head_commit(repository_root),
        "printer": {
            "profile_id": printer_profile["profile_id"],
            "name": printer_profile["name"],
            "bed_mm": printer_profile["build_volume_mm"],
        },
        "slicer_profile_id": slicer_profile["profile_id"],
        "minutes": sum(item["minutes"] for item in ordered),
        "filament_g": round(sum(item["filament_g"] for item in ordered), 1),
        "prints": ordered,
        "left_off": left_off,
        "without_notes": [
            item["id"]
            for item in ordered
            if item["notes"] is None and item["kind"] == "trial"
        ],
    }


def write_page(data, output):
    """print-day.json and index.html, the data inlined so it opens from disk."""
    text = json.dumps(data, indent=2)
    (output / "print-day.json").write_text(text + "\n", encoding="utf-8")
    template = PAGE_TEMPLATE.read_text(encoding="utf-8")
    if template.count(DATA_MARKER) != 1:
        raise ValueError(f"{PAGE_TEMPLATE} must hold {DATA_MARKER} exactly once")
    inlined = json.dumps(data).replace("</", "<\\/")
    (output / "index.html").write_text(
        template.replace(DATA_MARKER, inlined), encoding="utf-8"
    )


def duration(minutes):
    """Minutes as the page shows them: "18 min" or "2 h 41 min"."""
    minutes = round(minutes)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def run_print_day(
    arguments,
    *,
    read_design,
    generate_parts,
    load_printer_profile,
    export_parts,
    feature_validator,
    stl_feature_validator,
    repository_root,
    slicer=slice_models,
):
    parser = argparse.ArgumentParser(prog="zcad print-day", description=__doc__)
    parser.add_argument("--trials", type=Path, default=Path("trials"))
    parser.add_argument("--output", type=Path, default=Path("print-day"))
    parser.add_argument(
        "--printer-profile",
        type=Path,
        default=Path("profiles/printers/bambu-lab-a1-mini.json"),
    )
    parser.add_argument(
        "--slicer-profile",
        type=Path,
        default=Path("profiles/slicers/bambu-studio-a1-mini-petg-catalog.json"),
    )
    parser.add_argument(
        "--core-evidence",
        type=Path,
        help="zcad-core's evidence/ for its calibration coupons "
        "(default: beside the installed zcad_core)",
    )
    parser.add_argument(
        "--no-coupons",
        action="store_true",
        help="Leave zcad-core's calibration coupons off the page",
    )
    args = parser.parse_args(arguments)
    output = args.output.resolve()
    core_evidence = (
        None if args.no_coupons else (args.core_evidence or core_evidence_root())
    )
    with redirect_stdout(sys.stderr):
        printer_profile = load_printer_profile(args.printer_profile)
    prepare_output(output)
    data = build_print_day(
        args.trials.resolve(),
        output,
        repository_root=Path(repository_root).resolve(),
        printer_profile=printer_profile,
        slicer_profile_path=args.slicer_profile,
        read_design=read_design,
        generate_parts=generate_parts,
        export_parts=export_parts,
        feature_validator=feature_validator,
        stl_feature_validator=stl_feature_validator,
        slicer=slicer,
        core_evidence=core_evidence,
    )
    write_page(data, output)
    for number, item in enumerate(data["prints"], start=1):
        print(
            f"{number}. {item['id']:<44} {duration(item['minutes']):>12} "
            f"{item['filament_g']:6.1f} g  {len(item['plates'])} plate(s)"
        )
    for item in data["left_off"]:
        print(f"   left off {item['id']}: {item['why']}")
    print(f"Print day: {output / 'index.html'}")

"""Build the print-day page: every open physical-fit trial, sliced and ready.

zcad-core's prints join the page too: every zcad-core design whose latest
trial is open and whose slice is ready, as zcad-core's own
scripts/build-print-day.py finds them in the zcad-core checkout's evidence
(fixtures, enclosures, calibration and joint coupons, boats, Gridfinity
parts). The page takes from that data, never from zcad-core's records
directly: each print's plates and figures, its checks, measurements, a joint
coupon's rungs and a Gridfinity part's fit, its disposition choices and its
print notes. A print sliced for another printer is left off. Their answers go
back through zcad-core's scripts/record-print-day.py; zcad record-trial
writes the files it reads.

A trial is a folder under trials/ with a trial.md whose Decision section
still reads "Pending". Its Source evidence names what to print: a design
(designs/<name>.json, a board-display design included), which is exported
and sliced as zcad slice-catalog does, or an evidence package (evidence/<id>, with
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
import tempfile
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

import cadquery as cq
from zcad_core.features.benchmark_boat_trial import CHECKS as BOAT_CHECKS
from zcad_core.features.calibration_coupon import CHECKS as COUPON_CHECKS
from zcad_core.printing.bambu import slice_models

from zcad.compensation import compensate_design, load_compensation_for_slicer
from zcad.slice_catalog import slice_design, slice_part, sliced_entry, solid, too_big

PRINT_DAY_SCHEMA_VERSION = "1.0"
PAGE_TEMPLATE = Path(__file__).with_name("print_day_page.html")
DATA_MARKER = "/*PRINT_DAY_DATA*/null"
NOTE_FIELDS = {"watch": list, "have": list, "optional": bool, "after": str}
# zcad-core's calibration prints, which go first on the day.
CORE_COUPONS = frozenset({"coupon.json", "joint-coupon.json", "boat.json"})
# The checks zcad-core's recorder needs answered for a coupon or a boat; the
# rest of theirs (a coupon's tongues, a boat's bridges and marks) may be
# skipped. Every other kind's checks must all be answered.
REQUIRED_CHECKS = {
    "coupon.json": frozenset(name for name, _ in COUPON_CHECKS),
    "boat.json": frozenset(name for name, _ in BOAT_CHECKS),
}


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


def core_root():
    """The zcad-core checkout the installed zcad_core comes from."""
    import zcad_core

    return Path(zcad_core.__file__).resolve().parents[2]


def build_core_print_day(core):
    """zcad-core's print-day data for its own evidence, from its
    scripts/build-print-day.py, run into a scratch folder."""
    script = core / "scripts" / "build-print-day.py"
    if not script.is_file():
        raise FileNotFoundError(f"{script} is missing; update the zcad-core checkout")
    with tempfile.TemporaryDirectory() as scratch:
        output = Path(scratch) / "print-day"
        run = subprocess.run(
            [
                sys.executable,
                str(script),
                "--evidence-root",
                str(core / "evidence"),
                "--output",
                str(output),
            ],
            capture_output=True,
            text=True,
        )
        if run.returncode != 0:
            raise RuntimeError(f"zcad-core's build-print-day.py failed:\n{run.stderr}")
        return json.loads((output / "print-day.json").read_text(encoding="utf-8"))


def machine_of(printer_profile):
    """The Bambu Studio machine preset a slice for this printer names."""
    nozzle = printer_profile["configured_nozzle_diameter_mm"]
    return f"{printer_profile['name']} {nozzle} nozzle"


def candidate_id_of(core, entry):
    """The id zcad-core's recorder finds this print by: a fixture's
    candidate_id, otherwise the build's folder name."""
    if entry["record"] == "candidate.json":
        record = core / "evidence" / entry["id"] / "candidate.json"
        return json.loads(record.read_text(encoding="utf-8"))["candidate_id"]
    return entry["id"].rsplit("/", 1)[-1]


def core_plate(core, entry, plate, output):
    """One plate of a zcad-core print, its G-code copied beside the page, and
    the machine it was sliced for."""
    folder = core / "evidence" / entry["id"]
    summary = json.loads(
        (folder / plate["plate"] / "slice-summary.json").read_text(encoding="utf-8")
    )
    source = Path(plate["gcode"])
    source = source if source.is_absolute() else core / source
    gcode = output / "zcad-core" / entry["id"] / plate["plate"] / source.name
    gcode.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, gcode)
    support_seconds = sum(
        time
        for feature, time in summary.get("feature_type_times_seconds", {}).items()
        if "upport" in feature
    )
    part = plate["part"] or (
        Path(plate["plate"]).name
        if plate["plate"] != "slice"
        else entry["record"].removesuffix(".json")
    )
    return summary.get("presets", {}).get("machine"), {
        "part": part,
        "orientation": summary.get("orientation") or "as modelled",
        "supports": summary.get("applied_settings", {}).get("enable_support") == "1",
        "supports_built": support_seconds > 0,
        "minutes": round(plate["minutes"]),
        "support_minutes": round(support_seconds / 60),
        "filament_g": round(plate["grams"], 1),
        "slicer_warning": plate["warning"] or "",
        "gcode": str(gcode.relative_to(output)),
    }


def core_prints(data, core, output, printer_profile):
    """zcad-core's ready prints from its print-day data: (prints, left_off)."""
    machine = machine_of(printer_profile)
    prints = []
    left_off = [
        {"id": f"zcad-core/{item['id']}", "why": item["why"]}
        for item in data["left_off"]
    ]
    for entry in data["prints"]:
        print_id = f"zcad-core/{entry['id']}"
        try:
            sliced = [
                core_plate(core, entry, plate, output) for plate in entry["plates"]
            ]
        except OSError as error:
            left_off.append({"id": print_id, "why": f"{type(error).__name__}: {error}"})
            continue
        others = sorted({str(name) for name, _ in sliced if name != machine})
        if others:
            shutil.rmtree(output / "zcad-core" / entry["id"])
            left_off.append({"id": print_id, "why": f"sliced for {', '.join(others)}"})
            continue
        required = REQUIRED_CHECKS.get(entry["record"])
        prints.append(
            {
                "id": print_id,
                "kind": "core",
                "record": entry["record"],
                "candidate_id": candidate_id_of(core, entry),
                "title": entry["name"],
                "purpose": entry["kind"]
                + (f" for {entry['for']}" if entry.get("for") else ""),
                "source": f"zcad-core evidence/{entry['id']}",
                "coupon": entry["record"] in CORE_COUPONS,
                "minutes": round(entry["minutes"]),
                "filament_g": round(entry["grams"], 1),
                "plates": [plate for _, plate in sliced],
                "checks": [
                    {
                        **check,
                        "skippable": required is not None
                        and check["name"] not in required,
                    }
                    for check in entry["checks"]
                ],
                "measurements": entry["measurements"],
                "rungs": entry["rungs"],
                "fit": entry["fit"],
                "observations": [],
                "outcomes": entry["dispositions"],
                "boundary": [
                    "Recorded with zcad-core's scripts/record-print-day.py; "
                    "zcad record-trial writes its answer files."
                ],
                "notes": entry["notes"],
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
    core=None,
    core_data=None,
    compensation=None,
):
    """Slice every open trial, add the zcad-core checkout ``core``'s ready
    prints when given (from ``core_data``, or zcad-core's own
    build-print-day.py), and return the print-day data. With a
    ``compensation``, every trial that prints a design is built compensated;
    an evidence package is frozen and zcad-core slices its own, so neither
    is."""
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
        changes = None
        try:
            if kind == "design":
                record = None
                with redirect_stdout(sys.stderr):
                    design = read_design(path)
                    if compensation is not None:
                        design, changes = compensate_design(design, compensation)
                        record = compensation.record(changes) if changes else None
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
                    compensation_record=record,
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
                # The sizes a compensation profile changed: None when there
                # is no profile, or the print cannot take one (a package).
                "compensation": changes,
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

    if core is not None:
        print("Reading zcad-core's prints…", file=sys.stderr, flush=True)
        found, found_left_off = core_prints(
            core_data or build_core_print_day(core), core, output, printer_profile
        )
        prints.extend(found)
        left_off.extend(found_left_off)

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
        "compensation": None if compensation is None else compensation.summary(),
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
        "--core",
        type=Path,
        help="The zcad-core checkout whose ready prints join the page "
        "(default: the one zcad_core is installed from)",
    )
    parser.add_argument(
        "--no-core",
        action="store_true",
        help="Leave zcad-core's prints off the page",
    )
    parser.add_argument(
        "--compensation-profile",
        type=Path,
        help="Build every trial that prints a design compensated by this "
        "zcad-core profile, measured on the printer with the slicer profile's "
        "material",
    )
    args = parser.parse_args(arguments)
    output = args.output.resolve()
    core = None if args.no_core else (args.core or core_root()).resolve()
    with redirect_stdout(sys.stderr):
        printer_profile = load_printer_profile(args.printer_profile)
    compensation = (
        None
        if args.compensation_profile is None
        else load_compensation_for_slicer(
            args.compensation_profile,
            printer_profile=printer_profile,
            slicer_profile=json.loads(args.slicer_profile.read_text(encoding="utf-8")),
        )
    )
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
        core=core,
        compensation=compensation,
    )
    write_page(data, output)
    width = max((len(item["id"]) for item in data["prints"]), default=0)
    for number, item in enumerate(data["prints"], start=1):
        print(
            f"{number:>2}. {item['id']:<{width}} {duration(item['minutes']):>10} "
            f"{item['filament_g']:6.1f} g  {len(item['plates'])} plate(s)"
            + ("  compensated" if item.get("compensation") else "")
        )
    for item in data["left_off"]:
        print(f"   left off {item['id']}: {item['why']}")
    print(f"Print day: {output / 'index.html'}")

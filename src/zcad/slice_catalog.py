"""Slice catalog designs for a Bambu printer and report time, filament and fit.

Each design is built and exported through the normal exporter (the same STL
bytes an export gives), then every part is sliced on a plate of its own with
zcad-core's Bambu Studio driver, in the orientation it is modelled in. A part
with too little of itself flat on the bed is sliced with supports from the
build plate (zcad_core.printing.bed), unless turning it onto another face of
its bounding box puts more of it on the bed: then that turned copy is sliced
instead. A design with a part that does not fit the printer's bed, turned
either way about Z, is reported as needing a larger printer and not sliced.

Writes to the output folder, one subfolder per design:
- export/: the STEP, STL and metadata files from the exporter
- slice/<part>/: slice-summary.json, plate_1.gcode and Bambu's settings
- slice-report.json at the top: every design's status, time and grams
"""

import argparse
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import cadquery as cq
from zcad_core.exporters import ExportRequest
from zcad_core.printing.bambu import slice_models
from zcad_core.printing.bed import bed_contact, laid_flat

from zcad.compensation import (
    compensate_design,
    load_compensation_for_slicer,
    write_compensation_record,
)

REPORT_SCHEMA_VERSION = "1.0"
# Bambu's arrange keeps parts this far inside the bed's edge; a part within
# this much of the bed size is reported as not fitting rather than risked.
EDGE_MARGIN_MM = 2.0


def catalog_entries(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("schema_version") != "1.0" or not value.get("designs"):
        raise ValueError("Catalog requires schema 1.0 and nonempty designs")
    return [(name, (path.parent / name).resolve()) for name in value["designs"]]


def solid(part):
    """The CadQuery shape of a built part."""
    if isinstance(part, cq.Shape):
        return part
    shapes = [value for value in part.vals() if isinstance(value, cq.Shape)]
    if len(shapes) == 1:
        return shapes[0]
    return cq.Compound.makeCompound(shapes)


def fits(size, bed):
    """Whether a part of size (x, y, z) fits the bed turned either way about Z."""
    x, y, z = size
    bx, by = (bed[axis] - EDGE_MARGIN_MM for axis in "xy")
    return z <= bed["z"] and ((x <= bx and y <= by) or (y <= bx and x <= by))


def size_of(shape):
    box = shape.BoundingBox()
    return (box.xlen, box.ylen, box.zlen)


def too_big(shapes, bed):
    """The TOO_BIG entry for parts that do not fit the bed, or None if all fit."""
    sizes = {name: size_of(shape) for name, shape in shapes.items()}
    over = {name: size for name, size in sizes.items() if not fits(size, bed)}
    if not over:
        return None
    return {
        "status": "TOO_BIG",
        "message": "Needs a printer with a larger bed",
        "parts": {
            name: {"size_mm": [round(v, 1) for v in size]}
            for name, size in over.items()
        },
    }


def slice_part(
    name,
    shape,
    stl_path,
    folder,
    *,
    printer_profile,
    slicer_profile_path,
    summary_fields,
    slicer=slice_models,
):
    """Slice one part's STL on a plate of its own into folder/slice/<name>.

    A part with too little of itself on the bed is sliced turned onto a better
    face if there is one, otherwise with supports from the build plate."""
    bed = printer_profile["build_volume_mm"]
    contact = bed_contact(shape)
    model, orientation = stl_path, "as modelled"
    if contact.needs_support:
        flat = laid_flat(shape)
        flat_contact = bed_contact(flat)
        if flat_contact.share > contact.share and fits(size_of(flat), bed):
            model = folder / "slice" / f"{name}.laid-flat.stl"
            model.parent.mkdir(parents=True, exist_ok=True)
            # the exporter's own tessellation settings: CadQuery's defaults
            cq.exporters.export(flat, str(model))
            contact, orientation = flat_contact, "laid flat"
    sliced = slicer(
        [model],
        folder / "slice" / name,
        slicer_profile_path=slicer_profile_path,
        supports=contact.needs_support,
        summary_fields={
            **summary_fields,
            "part_name": name,
            "printer_profile_id": printer_profile["profile_id"],
        },
    )
    summary = sliced.summary
    support_seconds = sum(
        time
        for feature, time in summary["feature_type_times_seconds"].items()
        if "upport" in feature
    )
    return {
        "size_mm": [round(v, 1) for v in size_of(shape)],
        "orientation": orientation,
        "bed_share": round(contact.share, 2),
        # Allowed: Bambu was told to build support from the plate where needed.
        "supports": contact.needs_support,
        # Built: it found an overhang and did. A part laid flat that is only
        # allowed support gets none, at no cost.
        "supports_built": support_seconds > 0,
        "seconds": summary["estimated_print_time_seconds"],
        "minutes": round(summary["estimated_print_time_seconds"] / 60),
        "support_minutes": round(support_seconds / 60),
        "filament_g": round(summary["filament_used_g"], 1),
        "grams": summary["filament_used_g"],
        "slicer_warning": summary["slicer_warning"],
        "gcode": str(sliced.gcode_path.relative_to(folder)),
    }


def sliced_entry(parts):
    """A design's SLICED entry from its parts' entries, totalled unrounded."""
    seconds = sum(part.pop("seconds") for part in parts.values())
    grams = sum(part.pop("grams") for part in parts.values())
    return {
        "status": "SLICED",
        "minutes": round(seconds / 60),
        "filament_g": round(grams, 1),
        "parts": parts,
    }


def slice_design(
    design,
    parts,
    folder,
    *,
    printer_profile,
    slicer_profile_path,
    export_parts,
    feature_validator,
    stl_feature_validator,
    repository_root,
    slicer=slice_models,
    compensation_record=None,
):
    """Export a design's parts and slice each one; return the design's entry.
    A compensated design's record is written beside its exports."""
    shapes = {name: solid(part) for name, part in parts.items()}
    over = too_big(shapes, printer_profile["build_volume_mm"])
    if over:
        return over

    with redirect_stdout(sys.stderr):
        exported = export_parts(
            ExportRequest(
                design_name=design["name"],
                design_type=design["type"],
                parameters=design.get("parameters", {}),
                parts=parts,
                output_directory=folder / "export",
                printer_profile=printer_profile,
                repository_root=repository_root,
                feature_validator=feature_validator,
                stl_feature_validator=stl_feature_validator,
            )
        )
    if compensation_record is not None:
        write_compensation_record(folder / "export", exported, compensation_record)

    return sliced_entry(
        {
            part.part_name: slice_part(
                part.part_name,
                shapes[part.part_name],
                part.stl_path,
                folder,
                printer_profile=printer_profile,
                slicer_profile_path=slicer_profile_path,
                summary_fields={"design_name": design["name"]},
                slicer=slicer,
            )
            for part in exported.parts
        }
    )


def summary_line(item):
    """One design's result, as the plain-text report prints it."""
    if item["status"] != "SLICED":
        return f"{item['status']}: {item.get('message') or item['error']['message']}"
    hours = item["minutes"] / 60
    supported = sum(part["supports_built"] for part in item["parts"].values())
    note = f", supports on {supported} part(s)" if supported else ""
    if item.get("compensation"):
        note += ", compensated"
    return f"{hours:5.1f} h {item['filament_g']:6.1f} g{note}"


def run_slice_catalog(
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
    parser = argparse.ArgumentParser(prog="zcad slice-catalog", description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--printer-profile", type=Path, required=True)
    parser.add_argument("--slicer-profile", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--design",
        action="append",
        default=[],
        help="Slice only this catalog entry (repeatable)",
    )
    parser.add_argument(
        "--compensation-profile",
        type=Path,
        help="Build each design compensated by this zcad-core profile, measured "
        "on the printer with the slicer profile's material",
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(arguments)

    try:
        entries = catalog_entries(args.catalog)
        if args.design:
            unknown = set(args.design) - {name for name, _ in entries}
            if unknown:
                raise ValueError(f"Not in the catalog: {', '.join(sorted(unknown))}")
            entries = [entry for entry in entries if entry[0] in args.design]
        with redirect_stdout(sys.stderr):
            printer = load_printer_profile(args.printer_profile)
        slicer_profile = json.loads(args.slicer_profile.read_text(encoding="utf-8"))
        if slicer_profile.get("printer_profile_id") != printer["profile_id"]:
            raise ValueError(
                f"Slicer profile is for {slicer_profile.get('printer_profile_id')}, "
                f"printer profile is {printer['profile_id']}"
            )
        compensation = (
            None
            if args.compensation_profile is None
            else load_compensation_for_slicer(
                args.compensation_profile,
                printer_profile=printer,
                slicer_profile=slicer_profile,
            )
        )
        output = (
            args.output or Path(tempfile.mkdtemp(prefix="zcad-slice-catalog-"))
        ).resolve()
        output.mkdir(parents=True, exist_ok=True)
        if any(output.iterdir()):
            raise FileExistsError(f"Output folder is not empty: {output}")
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(
            json.dumps(
                {
                    "schema_version": REPORT_SCHEMA_VERSION,
                    "status": "ERROR",
                    "error": str(error),
                }
            )
        )
        raise SystemExit(2) from None

    results = []
    for name, path in entries:
        folder = output / Path(name).with_suffix("")
        print(f"Slicing {name}…", file=sys.stderr, flush=True)
        try:
            with redirect_stdout(sys.stderr):
                design = read_design(path)
                record = changes = None
                if compensation is not None:
                    design, changes = compensate_design(design, compensation)
                    record = compensation.record(changes) if changes else None
                parts = generate_parts(design)
            entry = slice_design(
                design,
                parts,
                folder,
                printer_profile=printer,
                slicer_profile_path=args.slicer_profile,
                export_parts=export_parts,
                feature_validator=feature_validator,
                stl_feature_validator=stl_feature_validator,
                repository_root=repository_root,
                slicer=slicer,
                compensation_record=record,
            )
            if changes:
                entry["compensation"] = changes
        except Exception as error:  # one design failing must not stop the rest
            entry = {
                "status": "FAILED",
                "error": {"type": type(error).__name__, "message": str(error)},
            }
        results.append({"path": name, **entry})
        print(f"  {entry['status']}", file=sys.stderr, flush=True)

    counts = {
        status: sum(item["status"] == status for item in results)
        for status in ("SLICED", "TOO_BIG", "FAILED")
    }
    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "status": "FAIL" if counts["FAILED"] else "PASS",
        "printer_profile_id": printer["profile_id"],
        "slicer_profile_id": slicer_profile["profile_id"],
        "compensation": None if compensation is None else compensation.summary(),
        "output": str(output),
        "design_count": len(results),
        "counts": counts,
        "results": results,
    }
    (output / "slice-report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        for item in results:
            print(f"{item['path']:<48} {summary_line(item)}")
        print(f"Slice catalog: {report['status']} {counts}")
        print(f"Report: {output / 'slice-report.json'}")
    if report["status"] != "PASS":
        raise SystemExit(1)

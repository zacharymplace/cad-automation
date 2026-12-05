import json
from pathlib import Path
from types import SimpleNamespace

import cadquery as cq
import pytest

from zcad.slice_catalog import fits, run_slice_catalog, slice_design, summary_line

BED = {"x": 180, "y": 180, "z": 180}
PRINTER = {"profile_id": "test-printer", "build_volume_mm": BED}


def flat_box():
    return cq.Workplane().box(40, 30, 10, centered=(True, True, False))


def plate_on_a_pin():
    """A plate held off the bed by a pin: little of it on the bed as built,
    all of its top face if it is turned over."""
    plate = (
        cq.Workplane().workplane(offset=2).box(40, 40, 3, centered=(True, True, False))
    )
    return plate.union(cq.Workplane().circle(1).extrude(2))


def fake_export(request):
    request.output_directory.mkdir(parents=True)
    parts = []
    for name, part in request.parts.items():
        path = request.output_directory / f"{name}.stl"
        cq.exporters.export(part, str(path))
        parts.append(SimpleNamespace(part_name=name, stl_path=path))
    return SimpleNamespace(parts=parts)


class FakeSlicer:
    def __init__(self):
        self.calls = []

    def __call__(
        self, models, output, *, slicer_profile_path, supports, summary_fields
    ):
        self.calls.append({"models": models, "supports": supports, **summary_fields})
        output.mkdir(parents=True)
        gcode = output / "plate_1.gcode"
        gcode.write_text("G1 X1 Y1 E1\n")
        return SimpleNamespace(
            gcode_path=gcode,
            summary={
                "estimated_print_time_seconds": 3000,
                "filament_used_g": 12.34,
                "feature_type_times_seconds": {
                    "Outer wall": 2400,
                    "Support": 600 if supports else 0,
                },
                "slicer_warning": "",
            },
        )


def slice_one(parts, tmp_path, slicer):
    return slice_design(
        {"name": "thing", "type": "test"},
        parts,
        tmp_path / "thing",
        printer_profile=PRINTER,
        slicer_profile_path=Path("unused.json"),
        export_parts=fake_export,
        feature_validator=None,
        stl_feature_validator=None,
        repository_root=tmp_path,
        slicer=slicer,
    )


def test_fits_turned_either_way_about_z_inside_the_edge_margin():
    assert fits((170, 100, 50), BED)
    assert fits((100, 170, 50), BED)
    assert not fits((179, 100, 50), BED)  # inside the bed, but not its margin
    assert not fits((100, 100, 181), BED)
    assert fits((100, 100, 180), BED)


def test_a_design_too_big_for_the_bed_is_not_exported_or_sliced(tmp_path):
    slicer = FakeSlicer()
    big = cq.Workplane().box(200, 30, 10)
    entry = slice_one({"main": flat_box(), "base": big}, tmp_path, slicer)

    assert entry["status"] == "TOO_BIG"
    assert list(entry["parts"]) == ["base"]
    assert slicer.calls == []
    assert not (tmp_path / "thing").exists()


def test_a_flat_part_is_sliced_as_modelled_without_supports(tmp_path):
    slicer = FakeSlicer()
    entry = slice_one({"main": flat_box(), "lid": flat_box()}, tmp_path, slicer)

    assert entry["status"] == "SLICED"
    assert entry["minutes"] == 100 and entry["filament_g"] == 24.7
    part = entry["parts"]["main"]
    assert part["orientation"] == "as modelled" and part["supports"] is False
    assert part["gcode"] == "slice/main/plate_1.gcode"
    assert slicer.calls[0]["models"] == [tmp_path / "thing/export/main.stl"]
    assert slicer.calls[0]["printer_profile_id"] == "test-printer"


def test_a_part_off_the_bed_is_turned_over_rather_than_supported(tmp_path):
    slicer = FakeSlicer()
    entry = slice_one({"main": plate_on_a_pin()}, tmp_path, slicer)

    part = entry["parts"]["main"]
    assert part["orientation"] == "laid flat"
    assert part["supports"] is False and part["bed_share"] > 0.9
    assert slicer.calls[0]["models"] == [tmp_path / "thing/slice/main.laid-flat.stl"]


def run(tmp_path, *extra, slicer=None, printer_id="test-printer"):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps({"schema_version": "1.0", "designs": ["a.json", "b.json"]})
    )
    printer = tmp_path / "printer.json"
    printer.write_text(json.dumps(PRINTER))
    slicer_profile = tmp_path / "slicer.json"
    slicer_profile.write_text(
        json.dumps({"profile_id": "s", "printer_profile_id": printer_id})
    )
    run_slice_catalog(
        [
            str(catalog),
            "--printer-profile",
            str(printer),
            "--slicer-profile",
            str(slicer_profile),
            "--output",
            str(tmp_path / "out"),
            *extra,
        ],
        read_design=lambda path: {"name": path.stem, "type": "test"},
        generate_parts=lambda design: {"main": flat_box()},
        load_printer_profile=lambda path: json.loads(path.read_text()),
        export_parts=fake_export,
        feature_validator=None,
        stl_feature_validator=None,
        repository_root=tmp_path,
        slicer=slicer or FakeSlicer(),
    )
    return json.loads((tmp_path / "out/slice-report.json").read_text())


def test_the_catalog_report_counts_every_design(tmp_path):
    report = run(tmp_path)

    assert report["status"] == "PASS"
    assert report["counts"] == {"SLICED": 2, "TOO_BIG": 0, "FAILED": 0}
    assert [item["path"] for item in report["results"]] == ["a.json", "b.json"]


def test_design_picks_catalog_entries(tmp_path):
    report = run(tmp_path, "--design", "b.json")

    assert [item["path"] for item in report["results"]] == ["b.json"]


def test_a_failed_slice_fails_the_report_and_names_the_error(tmp_path, capsys):
    def broken(*args, **kwargs):
        raise RuntimeError("Bambu said no")

    with pytest.raises(SystemExit) as stopped:
        run(tmp_path, slicer=broken)

    assert stopped.value.code == 1
    report = json.loads((tmp_path / "out/slice-report.json").read_text())
    assert report["counts"]["FAILED"] == 2
    assert report["results"][0]["error"]["message"] == "Bambu said no"


def test_a_slicer_profile_for_another_printer_is_refused(tmp_path, capsys):
    with pytest.raises(SystemExit) as stopped:
        run(tmp_path, printer_id="other-printer")

    assert stopped.value.code == 2
    assert "other-printer" in json.loads(capsys.readouterr().out)["error"]


def compensation_profile(tmp_path, *, printer="test-printer", material="petg"):
    from zcad_core.profiles.compensation import COMPENSATION_SCHEMA_VERSION

    path = tmp_path / "compensation.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": COMPENSATION_SCHEMA_VERSION,
                "profile_id": f"{printer}-{material}",
                "printer_profile_id": printer,
                "material_profile_id": material,
                "version": 1,
                "figures": {
                    "hole_shortfall_mm": {
                        "mean_mm": 0.2,
                        "stdev_mm": 0.01,
                        "samples": 3,
                    }
                },
            }
        )
    )
    return path


def test_a_compensation_profile_builds_each_design_that_takes_it(tmp_path):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps({"schema_version": "1.0", "designs": ["box.json", "tray.json"]})
    )
    printer = tmp_path / "printer.json"
    printer.write_text(json.dumps(PRINTER))
    slicer_profile = tmp_path / "slicer.json"
    slicer_profile.write_text(
        json.dumps(
            {
                "profile_id": "s",
                "printer_profile_id": "test-printer",
                "material_profile_id": "petg",
            }
        )
    )
    designs = {
        "box": {"type": "enclosure", "parameters": {"mounting_hole_diameter": 3.2}},
        "tray": {"type": "tray", "parameters": {}},
    }
    built = {}

    def export(request):
        exported = fake_export(request)
        for part in exported.parts:
            part.stem = f"{request.design_name}-{part.part_name}"
        return SimpleNamespace(design_name=request.design_name, parts=exported.parts)

    def generate(design):
        built[design["name"]] = design["parameters"]
        return {"main": flat_box()}

    run_slice_catalog(
        [
            str(catalog),
            "--printer-profile",
            str(printer),
            "--slicer-profile",
            str(slicer_profile),
            "--output",
            str(tmp_path / "out"),
            "--compensation-profile",
            str(compensation_profile(tmp_path)),
        ],
        read_design=lambda path: {"name": path.stem, **designs[path.stem]},
        generate_parts=generate,
        load_printer_profile=lambda path: json.loads(path.read_text()),
        export_parts=export,
        feature_validator=None,
        stl_feature_validator=None,
        repository_root=tmp_path,
        slicer=FakeSlicer(),
    )
    report = json.loads((tmp_path / "out/slice-report.json").read_text())

    assert built["box"]["mounting_hole_diameter"] == 3.4
    assert report["compensation"]["profile"]["profile_id"] == "test-printer-petg"
    box, tray = report["results"]
    assert box["compensation"] == [
        {"parameter": "mounting_hole_diameter", "from": 3.2, "to": 3.4}
    ]
    assert "compensation" not in tray
    record = json.loads((tmp_path / "out/box/export/box.compensation.json").read_text())
    assert record["parts"] == ["box-main"]
    assert not (tmp_path / "out/tray/export/tray.compensation.json").exists()


def test_a_profile_cannot_be_matched_to_a_slicer_profile_without_a_material(
    tmp_path, capsys
):
    with pytest.raises(SystemExit):
        run(tmp_path, "--compensation-profile", str(compensation_profile(tmp_path)))
    assert "names no material" in capsys.readouterr().out


def plate_between_pins():
    """No face of its bounding box lets it lie flat: supports are allowed."""
    plate = cq.Workplane().box(40, 40, 3)
    pin = cq.Workplane().circle(2).extrude(5)
    return plate.union(pin.translate((0, 0, 1.5))).union(pin.translate((0, 0, -6.5)))


def test_a_part_counts_as_supported_only_if_bambu_built_some(tmp_path):
    class NoOverhangFound(FakeSlicer):
        def __call__(self, models, output, **options):
            sliced = super().__call__(models, output, **options)
            sliced.summary["feature_type_times_seconds"]["Support"] = 0
            return sliced

    built = slice_one({"main": plate_between_pins()}, tmp_path, FakeSlicer())
    none = slice_one({"main": plate_between_pins()}, tmp_path / "b", NoOverhangFound())

    for entry in (built, none):
        assert entry["parts"]["main"]["supports"] is True
    assert built["parts"]["main"]["supports_built"] is True
    assert none["parts"]["main"]["supports_built"] is False
    assert summary_line({"status": "SLICED", **built}).endswith("supports on 1 part(s)")
    assert "supports" not in summary_line({"status": "SLICED", **none})

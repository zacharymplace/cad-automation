"""Tests for the print-day page builder, with a fake slicer."""

import json
from pathlib import Path
from types import SimpleNamespace

import cadquery as cq
import pytest

from zcad.print_day import (
    DATA_MARKER,
    build_print_day,
    core_prints,
    duration,
    prepare_output,
    print_order,
    read_notes,
    read_trial,
    source_of,
    write_page,
)

PRINTER = {
    "profile_id": "test-printer",
    "name": "Test Printer",
    "configured_nozzle_diameter_mm": 0.4,
    "build_volume_mm": {"x": 180, "y": 180, "z": 180},
}

TRIAL = """# Drip Tray Physical Fit Trial 001

## Purpose

Validate the drip tray through one
controlled physical print.

## Source evidence

- designs/{design}
- commit 2767450 (Refine drip tray spout)

## Required observations

- slicer profile
- basin-to-grid fit (does the grid seat flush)

## Decision

{decision}

Allowed outcomes:

- accept
- revise
- reject

## Boundary

No production-readiness claim is permitted from this trial.
"""


def write_trial(root, name, *, design="tray.json", decision="Pending physical test."):
    folder = root / "trials" / name
    folder.mkdir(parents=True)
    text = TRIAL.format(design=design, decision=decision)
    (folder / "trial.md").write_text(text)
    return folder


def write_design(root, name="tray.json", *, size=(40, 30, 10), kind="drip_tray"):
    (root / "designs").mkdir(exist_ok=True)
    design = {"name": name, "type": kind, "size": size}
    (root / "designs" / name).write_text(json.dumps(design))


def fake_export(request):
    request.output_directory.mkdir(parents=True)
    parts = []
    for name, part in request.parts.items():
        path = request.output_directory / f"{name}.stl"
        cq.exporters.export(part, str(path))
        parts.append(SimpleNamespace(part_name=name, stl_path=path))
    return SimpleNamespace(parts=parts)


def fake_slicer(models, output, *, slicer_profile_path, supports, summary_fields):
    output.mkdir(parents=True)
    gcode = output / "plate_1.gcode"
    gcode.write_text("G1 X1 Y1 E1\n")
    minutes = 30
    return SimpleNamespace(
        gcode_path=gcode,
        summary={
            "estimated_print_time_seconds": minutes * 60,
            "filament_used_g": 10.0,
            "feature_type_times_seconds": {"Outer wall": minutes * 60},
            "slicer_warning": "",
        },
    )


def build(root, **overrides):
    profile = root / "slicer.json"
    profile.write_text(json.dumps({"profile_id": "test-slicer"}))
    options = dict(
        repository_root=root,
        printer_profile=PRINTER,
        slicer_profile_path=profile,
        read_design=lambda path: json.loads(path.read_text()),
        generate_parts=lambda design: {
            "basin": cq.Workplane().box(*design["size"], centered=(True, True, False)),
            "grid": cq.Workplane().box(30, 20, 3, centered=(True, True, False)),
        },
        export_parts=fake_export,
        feature_validator=None,
        stl_feature_validator=None,
        slicer=fake_slicer,
    )
    options.update(overrides)
    output = root / "print-day"
    output.mkdir(exist_ok=True)
    return build_print_day(root / "trials", output, **options)


def test_a_trial_is_read_from_its_markdown(tmp_path):
    trial = read_trial(write_trial(tmp_path, "drip-tray-001"))

    assert trial["title"] == "Drip Tray Physical Fit Trial 001"
    assert trial["purpose"] == (
        "Validate the drip tray through one controlled physical print."
    )
    assert trial["observations"] == [
        "slicer profile",
        "basin-to-grid fit (does the grid seat flush)",
    ]
    assert trial["outcomes"] == ["accept", "revise", "reject"]
    assert trial["open"] is True
    assert trial["boundary"] == [
        "No production-readiness claim is permitted from this trial."
    ]


def test_a_decided_trial_is_not_open(tmp_path):
    folder = write_trial(tmp_path, "done-001", decision="Accepted on 2026-11-02.")

    assert read_trial(folder)["open"] is False


def test_a_trial_prints_its_catalog_design_or_evidence_package(tmp_path):
    write_design(tmp_path)
    package = tmp_path / "evidence" / "package-001"
    package.mkdir(parents=True)
    (package / "package.json").write_text("{}")

    assert source_of({"sources": ["designs/tray.json"]}, tmp_path) == (
        "design",
        tmp_path / "designs/tray.json",
    )
    assert source_of({"sources": ["package-001"]}, tmp_path) == ("package", package)
    assert (
        source_of({"sources": ["designs/missing.json", "commit abc"]}, tmp_path) is None
    )


def test_print_notes_are_checked_field_by_field(tmp_path):
    folder = tmp_path / "trial"
    folder.mkdir()
    assert read_notes(folder) is None

    (folder / "print-notes.json").write_text(json.dumps({"watch": ["Brim lifts"]}))
    assert read_notes(folder) == {
        "watch": ["Brim lifts"],
        "have": [],
        "optional": False,
        "after": None,
    }

    (folder / "print-notes.json").write_text(json.dumps({"colour": "red"}))
    with pytest.raises(ValueError, match="unknown field"):
        read_notes(folder)

    (folder / "print-notes.json").write_text(json.dumps({"optional": "yes"}))
    with pytest.raises(ValueError, match="optional must be a bool"):
        read_notes(folder)


def entry(name, minutes, *, coupon=False, optional=False, after=None):
    notes = {"watch": [], "have": [], "optional": optional, "after": after}
    return {
        "id": f"trials/{name}",
        "minutes": minutes,
        "coupon": coupon,
        "notes": notes,
    }


def test_print_order_puts_coupons_first_then_shortest_then_optional():
    prints = [
        entry("long", 200),
        entry("optional", 10, optional=True),
        entry("short", 30),
        entry("coupon", 90, coupon=True),
    ]

    assert [item["id"] for item in print_order(prints)] == [
        "trials/coupon",
        "trials/short",
        "trials/long",
        "trials/optional",
    ]


def test_a_print_with_after_follows_the_print_it_names():
    prints = [entry("lid", 10, after="base"), entry("base", 60), entry("other", 30)]

    assert [item["id"] for item in print_order(prints)] == [
        "trials/other",
        "trials/base",
        "trials/lid",
    ]


def test_open_trials_are_sliced_and_the_rest_left_off_with_why(tmp_path):
    write_design(tmp_path)
    write_design(tmp_path, "big.json", size=(200, 30, 10))
    write_trial(tmp_path, "tray-001")
    write_trial(tmp_path, "too-big-001", design="big.json")
    write_trial(tmp_path, "decided-001", decision="Accepted on 2026-11-02.")
    write_trial(tmp_path, "nothing-001", design="missing.json")

    data = build(tmp_path)

    assert [item["id"] for item in data["prints"]] == ["trials/tray-001"]
    tray = data["prints"][0]
    assert tray["source"] == "designs/tray.json"
    assert [plate["part"] for plate in tray["plates"]] == ["basin", "grid"]
    assert tray["plates"][0]["gcode"] == "tray-001/slice/basin/plate_1.gcode"
    assert (tmp_path / "print-day" / tray["plates"][0]["gcode"]).is_file()
    assert tray["minutes"] == 60 and tray["filament_g"] == 20.0
    assert data["minutes"] == 60
    assert data["without_notes"] == ["trials/tray-001"]
    why = {item["id"]: item["why"] for item in data["left_off"]}
    assert why["trials/decided-001"] == "decided: Accepted on 2026-11-02."
    assert "names no catalog design" in why["trials/nothing-001"]
    assert why["trials/too-big-001"] == (
        "Needs a printer with a larger bed than Test Printer"
    )


def test_an_evidence_package_is_sliced_from_its_frozen_files(tmp_path):
    package = tmp_path / "evidence" / "package-001"
    package.mkdir(parents=True)
    body = cq.Workplane().box(30, 20, 8, centered=(True, True, False))
    cq.exporters.export(body, str(package / "body.stl"))
    cq.exporters.export(body, str(package / "body.step"))
    manifest = {
        "package_id": "package-001",
        "representative_design": {
            "parts": [
                {
                    "role": "body",
                    "stl": "evidence/package-001/body.stl",
                    "step": "evidence/package-001/body.step",
                }
            ]
        },
    }
    (package / "package.json").write_text(json.dumps(manifest))
    folder = write_trial(tmp_path, "pkg-001")
    text = (folder / "trial.md").read_text().replace("designs/tray.json", "package-001")
    (folder / "trial.md").write_text(text)

    data = build(tmp_path)

    (plate,) = data["prints"][0]["plates"]
    assert data["prints"][0]["source"] == "evidence/package-001"
    assert plate["part"] == "body" and plate["supports"] is False


def test_the_page_inlines_its_data_and_cannot_be_broken_out_of(tmp_path):
    data = {"prints": [{"title": "</script><b>x</b>"}]}

    write_page(data, tmp_path)

    page = (tmp_path / "index.html").read_text()
    assert DATA_MARKER not in page
    assert "</script><b>" not in page
    assert json.loads((tmp_path / "print-day.json").read_text()) == data


def test_an_earlier_output_is_replaced_but_another_folder_is_refused(tmp_path):
    earlier = tmp_path / "earlier"
    earlier.mkdir()
    (earlier / "print-day.json").write_text("{}")
    (earlier / "stale.gcode").write_text("")
    prepare_output(earlier)
    assert list(earlier.iterdir()) == []

    other = tmp_path / "other"
    other.mkdir()
    (other / "notes.txt").write_text("keep")
    with pytest.raises(FileExistsError):
        prepare_output(other)
    assert (other / "notes.txt").read_text() == "keep"


def test_the_template_holds_the_data_marker_once():
    template = Path(__file__).parents[1] / "src/zcad/print_day_page.html"

    assert template.read_text().count(DATA_MARKER) == 1


def core_entry(core, design_id, record, *, machine="Test Printer 0.4 nozzle", **fields):
    """One print of zcad-core's print-day data, and its slice in a fixture
    zcad-core evidence tree."""
    folder = core / "evidence" / design_id
    (folder / "slice").mkdir(parents=True)
    (folder / "slice" / "plate_1.gcode").write_text("G1 X1 Y1 E1\n")
    summary = {
        "presets": {"machine": machine},
        "applied_settings": {"enable_support": "0"},
        "feature_type_times_seconds": {"Outer wall": 1066},
        "orientation": "as modelled (auto-orient off)",
    }
    (folder / "slice" / "slice-summary.json").write_text(json.dumps(summary))
    if record == "candidate.json":
        (folder / record).write_text(json.dumps({"candidate_id": "board-capture-r004"}))
    return {
        "id": design_id,
        "record": record,
        "kind": "Calibration coupon",
        "name": design_id.rsplit("/", 1)[-1],
        "for": None,
        "plates": [
            {
                "plate": "slice",
                "part": None,
                "minutes": 17.8,
                "grams": 7.51,
                "gcode": f"evidence/{design_id}/slice/plate_1.gcode",
                "gcode_sha256": "0" * 64,
                "warning": "",
            }
        ],
        "minutes": 17.8,
        "grams": 7.51,
        "checks": [
            {"name": "printed_cleanly", "guidance": "No warping."},
            {"name": "tongue_1_percent", "guidance": "Bend it."},
        ],
        "measurements": [
            {"name": "pocket_mm", "nominal_mm": 4.6, "guidance": "Inside jaws."}
        ],
        "rungs": [],
        "fit": None,
        "dispositions": ["measured", "fail"],
        "notes": None,
        **fields,
    }


def core_data(*entries, left_off=()):
    return {"prints": list(entries), "left_off": list(left_off), "without_notes": []}


def test_zcad_cores_ready_prints_join_print_day_from_its_data(tmp_path):
    core = tmp_path / "core"
    coupon = core_entry(core, "coupons/coupon-01", "coupon.json")
    fixture = core_entry(
        core,
        "board/validation-lab/candidates/r004",
        "candidate.json",
        kind="Validation Lab fixture",
        **{"for": "board"},
        dispositions=["pass", "revise", "reject"],
    )
    other = core_entry(
        core, "coupons/other-01", "coupon.json", machine="Big 0.4 nozzle"
    )
    output = tmp_path / "print-day"
    output.mkdir()
    data = core_data(
        coupon, fixture, other, left_off=[{"id": "boats/b1", "why": "no open trial"}]
    )

    prints, left_off = core_prints(data, core, output, PRINTER)

    by_id = {item["id"]: item for item in prints}
    assert list(by_id) == [
        "zcad-core/coupons/coupon-01",
        "zcad-core/board/validation-lab/candidates/r004",
    ]
    first = by_id["zcad-core/coupons/coupon-01"]
    assert first["kind"] == "core" and first["coupon"] is True
    assert first["candidate_id"] == "coupon-01"
    assert first["outcomes"] == ["measured", "fail"]
    # A coupon's own checks must be answered; its tongues may be skipped.
    assert [check["skippable"] for check in first["checks"]] == [False, True]
    (plate,) = first["plates"]
    assert plate["part"] == "coupon" and plate["minutes"] == 18
    assert plate["filament_g"] == 7.5 and plate["supports"] is False
    assert (output / plate["gcode"]).read_text() == "G1 X1 Y1 E1\n"

    board = by_id["zcad-core/board/validation-lab/candidates/r004"]
    assert board["candidate_id"] == "board-capture-r004"
    assert board["coupon"] is False
    assert board["purpose"] == "Validation Lab fixture for board"
    assert not any(check["skippable"] for check in board["checks"])
    assert {item["id"]: item["why"] for item in left_off} == {
        "zcad-core/boats/b1": "no open trial",
        "zcad-core/coupons/other-01": "sliced for Big 0.4 nozzle",
    }
    assert not (output / "zcad-core" / "coupons" / "other-01").exists()


def test_zcad_core_coupons_print_first_on_the_day(tmp_path):
    write_design(tmp_path)
    write_trial(tmp_path, "tray-001")
    core = tmp_path / "core"
    fixture = core_entry(
        core, "board/r004", "candidate.json", minutes=4.0, checks=[], measurements=[]
    )
    data = core_data(core_entry(core, "coupons/coupon-01", "coupon.json"), fixture)

    found = build(tmp_path, core=core, core_data=data)

    assert [item["id"] for item in found["prints"]] == [
        "zcad-core/coupons/coupon-01",
        "zcad-core/board/r004",
        "trials/tray-001",
    ]
    assert found["without_notes"] == ["trials/tray-001"]


def test_durations_read_like_the_page():
    assert duration(18) == "18 min"
    assert duration(161) == "2 h 41 min"
    assert duration(60) == "1 h 00 min"


def test_a_trial_can_print_a_board_display_design(tmp_path):
    from zcad.cli import generate_parts, read_design

    repository = Path(__file__).parents[1]
    (tmp_path / "designs" / "board-display").mkdir(parents=True)
    (tmp_path / "designs" / "board-display" / "pico2.json").write_text(
        (repository / "designs/board-display/pico2-oled.example.json").read_text()
    )
    write_trial(tmp_path, "pico2-002", design="board-display/pico2.json")

    data = build(tmp_path, read_design=read_design, generate_parts=generate_parts)

    assert data["left_off"] == []
    (trial,) = data["prints"]
    assert trial["source"] == "designs/board-display/pico2.json"
    assert trial["coupon"] is False
    assert [plate["part"] for plate in trial["plates"]] == ["body", "lid"]


def test_a_compensation_profile_builds_each_design_trial_compensated(tmp_path):
    from zcad.compensation import Compensation

    write_trial(tmp_path, "box-001", design="box.json")
    write_trial(tmp_path, "tray-001")
    write_design(tmp_path)
    (tmp_path / "designs" / "box.json").write_text(
        json.dumps(
            {
                "name": "box",
                "type": "enclosure",
                "size": (40, 30, 10),
                "parameters": {"mounting_hole_diameter": 3.2},
            }
        )
    )
    compensation = Compensation(
        hole_mm=0.2, profile={"profile_id": "test-printer-petg", "version": 1}
    )

    def read(path):
        design = json.loads(path.read_text())
        return {"parameters": {}, **design}

    def export(request):
        exported = fake_export(request)
        for part in exported.parts:
            part.stem = f"{request.design_name}-{part.part_name}"
        return SimpleNamespace(design_name=request.design_name, parts=exported.parts)

    data = build(
        tmp_path, read_design=read, export_parts=export, compensation=compensation
    )

    assert data["compensation"] == compensation.summary()
    prints = {item["id"]: item for item in data["prints"]}
    assert prints["trials/box-001"]["compensation"] == [
        {"parameter": "mounting_hole_diameter", "from": 3.2, "to": 3.4}
    ]
    assert prints["trials/tray-001"]["compensation"] == []
    assert (tmp_path / "print-day/box-001/export/box.compensation.json").is_file()


def test_without_a_profile_nothing_is_compensated(tmp_path):
    write_trial(tmp_path, "tray-001")
    write_design(tmp_path)

    data = build(tmp_path)

    assert data["compensation"] is None
    assert data["prints"][0]["compensation"] is None


def test_a_core_plate_counts_as_supported_only_if_bambu_built_some(tmp_path):
    from zcad.print_day import core_plate

    folder = tmp_path / "evidence" / "lid" / "slice"
    folder.mkdir(parents=True)
    (folder / "plate_1.gcode").write_text("G1\\n")

    def plate(support_seconds):
        (folder / "slice-summary.json").write_text(
            json.dumps(
                {
                    "applied_settings": {"enable_support": "1"},
                    "feature_type_times_seconds": {"Support": support_seconds},
                }
            )
        )
        _, found = core_plate(
            tmp_path,
            {"id": "lid", "record": "lid.json"},
            {
                "plate": "slice",
                "part": "lid",
                "gcode": "evidence/lid/slice/plate_1.gcode",
                "minutes": 10,
                "grams": 3.0,
                "warning": "",
            },
            tmp_path / f"out-{support_seconds}",
        )
        return found

    assert plate(0)["supports"] is True and plate(0)["supports_built"] is False
    assert plate(120)["supports_built"] is True

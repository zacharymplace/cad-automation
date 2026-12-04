"""A zcad-core compensation profile applied to this repository's fits."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from zcad_core.profiles.compensation import COMPENSATION_SCHEMA_VERSION

from zcad.compensation import (
    COMPENSATED_TYPES,
    Compensation,
    compensate_board_display,
    compensate_design,
    load_compensation,
)
from zcad.designs import parse_board_display_design
from zcad.generators.board_display_enclosure import (
    BoardDisplayEnclosureParameters,
    BoardFasteningStrategy,
    analyze_board_display_enclosure_fit,
    build_board_display_enclosure_result,
)

REPOSITORY = Path(__file__).parents[1]
PICO2 = parse_board_display_design({"schema_version": "1", "product": "PICO2_OLED"})


PRINTER = {"profile_id": "test-printer"}
PETG = {"profile_id": "petg"}


def write_profile(tmp_path, printer="test-printer", **means):
    path = tmp_path / "test-printer-petg.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": COMPENSATION_SCHEMA_VERSION,
                "profile_id": "test-printer-petg",
                "printer_profile_id": printer,
                "material_profile_id": "petg",
                "version": 2,
                "figures": {
                    figure: {"mean_mm": mean, "stdev_mm": 0.01, "samples": 3}
                    for figure, mean in means.items()
                },
            }
        )
    )
    return path


def test_a_profile_gives_its_hole_and_side_gap_figures_with_its_reference(tmp_path):
    path = write_profile(tmp_path, hole_shortfall_mm=0.184, side_gap_shortfall_mm=0.07)

    compensation = load_compensation(
        path, printer_profile=PRINTER, material_profile=PETG
    )

    assert compensation.hole_mm == 0.18 and compensation.side_gap_mm == 0.07
    assert compensation.profile["profile_id"] == "test-printer-petg"
    assert compensation.profile["version"] == 2
    assert len(compensation.profile["sha256"]) == 64


def test_a_figure_beyond_reason_is_clamped_and_a_missing_one_is_zero(tmp_path):
    clamped = load_compensation(
        write_profile(tmp_path, hole_shortfall_mm=1.6),
        printer_profile=PRINTER,
        material_profile=PETG,
    )

    assert clamped.hole_mm == 1.0 and clamped.side_gap_mm == 0.0
    side = load_compensation(
        write_profile(tmp_path, side_gap_shortfall_mm=0.9),
        printer_profile=PRINTER,
        material_profile=PETG,
    )
    assert side.side_gap_mm == 0.5


def test_a_profile_with_neither_figure_is_refused(tmp_path):
    path = write_profile(tmp_path, vertical_play_shortfall_mm=0.1)

    with pytest.raises(ValueError, match="neither a hole nor a side-gap figure"):
        load_compensation(path, printer_profile=PRINTER, material_profile=PETG)


def test_a_profile_measured_on_another_printer_is_refused(tmp_path):
    path = write_profile(tmp_path, printer="bambu-lab-a1", hole_shortfall_mm=0.2)

    with pytest.raises(
        ValueError, match="measured with printer bambu-lab-a1, but this build"
    ):
        load_compensation(
            path,
            printer_profile={"profile_id": "bambu-lab-a1-mini"},
            material_profile=PETG,
        )


def test_a_profile_measured_in_another_material_is_refused(tmp_path):
    path = write_profile(tmp_path, hole_shortfall_mm=0.2)

    with pytest.raises(ValueError, match="material petg, but this build is for pla"):
        load_compensation(
            path, printer_profile=PRINTER, material_profile={"profile_id": "pla"}
        )


def test_a_profile_that_names_no_printer_is_refused(tmp_path):
    path = write_profile(tmp_path, hole_shortfall_mm=0.2)
    document = json.loads(path.read_text())
    del document["printer_profile_id"]
    path.write_text(json.dumps(document))

    with pytest.raises(ValueError, match="names no printer"):
        load_compensation(path, printer_profile=PRINTER, material_profile=PETG)


def test_a_board_display_policy_takes_holes_and_side_gaps(tmp_path):
    policy = BoardDisplayEnclosureParameters(label="PICO2_OLED")

    compensated, changes = compensate_board_display(
        policy, Compensation(hole_mm=0.2, side_gap_mm=0.1)
    )

    assert compensated.hole_compensation_mm == 0.2
    assert compensated.internal_clearance_mm == 2.1
    assert compensated.connector_cutout_clearance_mm == 0.6
    assert compensated.display_window_clearance_mm == 0.6
    # Gaps between two printed parts wait for a joint profile.
    assert compensated.lid_clearance_mm == policy.lid_clearance_mm
    assert compensated.snap_clip_clearance_mm == policy.snap_clip_clearance_mm
    assert [entry["parameter"] for entry in changes] == [
        "hole_compensation_mm",
        "internal_clearance_mm",
        "connector_cutout_clearance_mm",
        "display_window_clearance_mm",
    ]


def test_no_compensation_changes_nothing():
    policy = BoardDisplayEnclosureParameters(label="PICO2_OLED")

    assert compensate_board_display(policy, Compensation()) == (policy, [])


def test_printed_standoff_holes_grow_and_the_fastening_check_expects_them():
    plain = build_board_display_enclosure_result(PICO2)
    policy, _ = compensate_board_display(plain.policy, Compensation(hole_mm=0.2))

    build = build_board_display_enclosure_result(PICO2, policy)

    for before, after in zip(
        plain.standoff_parameters, build.standoff_parameters, strict=True
    ):
        assert after.hole_diameter_mm == pytest.approx(before.hole_diameter_mm + 0.2)
    assert build.enclosure_parameters.mounting_hole_diameter == pytest.approx(
        plain.enclosure_parameters.mounting_hole_diameter + 0.2
    )
    findings = analyze_board_display_enclosure_fit(build).findings
    assert findings == analyze_board_display_enclosure_fit(plain).findings
    # The check reads the policy: told no compensation, it finds the holes off.
    unaware = replace(build, policy=plain.policy)
    assert len(analyze_board_display_enclosure_fit(unaware).findings) > len(findings)


def test_insert_pockets_and_pilots_grow_and_the_boss_keeps_its_outside():
    heat_set = BoardDisplayEnclosureParameters(
        label="PICO2_OLED",
        internal_clearance_mm=5.0,
        board_fastening_strategy=BoardFasteningStrategy.HEAT_SET_INSERT,
        board_fastener="M2",
    )
    plain = build_board_display_enclosure_result(PICO2, heat_set)
    policy, _ = compensate_board_display(heat_set, Compensation(hole_mm=0.15))

    build = build_board_display_enclosure_result(PICO2, policy)

    for boss in build.insert_boss_parameters:
        assert boss.insert_pocket_diameter_mm == pytest.approx(3.35)
        assert boss.pilot_hole_diameter_mm == pytest.approx(1.75)
        assert boss.boss_outer_diameter_mm == pytest.approx(
            plain.insert_boss_parameters[0].boss_outer_diameter_mm
        )
    findings = analyze_board_display_enclosure_fit(build).findings
    assert findings == analyze_board_display_enclosure_fit(plain).findings


def test_a_hole_compensation_beyond_zcad_cores_range_is_refused():
    with pytest.raises(ValueError, match="hole_compensation_mm must be from"):
        BoardDisplayEnclosureParameters(hole_compensation_mm=1.5).validate()


def test_a_design_takes_compensation_only_where_its_type_models_a_fit():
    enclosure = {"type": "enclosure", "parameters": {"mounting_hole_diameter": 3.2}}
    coupon = {"type": "tolerance_coupon", "parameters": {"hole_diameter": 3.2}}
    compensation = Compensation(hole_mm=0.2, side_gap_mm=0.1)

    compensated, changes = compensate_design(enclosure, compensation)

    assert compensated["parameters"]["mounting_hole_diameter"] == 3.4
    assert changes == [{"parameter": "mounting_hole_diameter", "from": 3.2, "to": 3.4}]
    assert enclosure["parameters"]["mounting_hole_diameter"] == 3.2
    # A coupon measures; it is never compensated.
    assert compensate_design(coupon, compensation) == (coupon, [])


def test_a_compensated_build_writes_its_record_and_a_plain_one_removes_it(
    tmp_path, capsys
):
    from zcad.cli import main

    profile = write_profile(
        tmp_path,
        printer="bambu-lab-a1-mini",
        hole_shortfall_mm=0.18,
        side_gap_shortfall_mm=0.06,
    )
    design = tmp_path / "pico2.json"
    design.write_text(json.dumps({"schema_version": "1", "product": "PICO2_OLED"}))
    output = tmp_path / "out"
    printer = REPOSITORY / "profiles/printers/bambu-lab-a1-mini.json"
    build = ["zcad", "design", "build", str(design), "--output", str(output)]
    build += ["--printer-profile", str(printer)]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.argv", [*build, "--compensation-profile", str(profile)])
        main()
    record = json.loads((output / "pico2-oled.compensation.json").read_text())

    assert record["profile"]["profile_id"] == "test-printer-petg"
    assert record["hole_mm"] == 0.18 and record["side_gap_mm"] == 0.06
    assert {"parameter": "hole_compensation_mm", "from": 0.0, "to": 0.18} in record[
        "changes"
    ]
    assert record["parts"] == ["pico2-oled-body", "pico2-oled-lid"]
    assert "Compensation record:" in capsys.readouterr().out

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.argv", build)
        main()
    assert not (output / "pico2-oled.compensation.json").exists()


def calibration_design(name):
    from zcad.cli import read_design

    return read_design(REPOSITORY / "designs" / "calibration" / name)


def test_a_pico2_fit_test_takes_what_the_enclosure_takes():
    design = calibration_design("pico2-oled-clips-reference.json")

    compensated, changes = compensate_design(
        design, Compensation(hole_mm=0.2, side_gap_mm=0.1)
    )

    assert {entry["parameter"]: entry["to"] for entry in changes} == {
        "mounting_hole_clearance_mm": 0.7,
        "board_clearance_mm": 2.1,
        "display_module_clearance_mm": 0.6,
        "display_window_clearance_mm": 0.5,
        # Not in the design: its default, 0.3, is what grows.
        "retention_clearance_mm": 0.4,
        # Added once across the whole opening, so both sides' worth.
        "usb_width_clearance_mm": 0.8,
    }
    parameters = compensated["parameters"]
    assert parameters["lid_clearance_mm"] == design["parameters"]["lid_clearance_mm"]
    assert parameters.get("usb_height_clearance_mm") == design["parameters"].get(
        "usb_height_clearance_mm"
    )


def test_the_usb_opening_widens_by_both_sides_even_when_a_plug_sets_it():
    from zcad.generators.calibration.pico2_enclosure_fit import (
        Pico2EnclosureFitParameters,
        _connector_cutout_parameters,
    )

    compensation = Compensation(side_gap_mm=0.1)
    for name in ("pico2-enclosure-fit.json", "pico2-oled-clips-usb-test-envelope.json"):
        design = calibration_design(name)
        compensated, _ = compensate_design(design, compensation)

        def opening(parameters):
            return _connector_cutout_parameters(
                Pico2EnclosureFitParameters(**parameters)
            ).opening_width_mm

        assert opening(compensated["parameters"]) == pytest.approx(
            opening(design["parameters"]) + 0.2
        ), name


def test_every_pico2_fit_test_builds_and_validates_compensated():
    from zcad_core.profiles.loading import load_printer_profile
    from zcad_core.validation.profile_rules import validate_design_and_parts

    from zcad.cli import generate_parts

    printer = load_printer_profile(
        REPOSITORY / "profiles/printers/bambu-lab-a1-mini.json"
    )
    compensation = Compensation(hole_mm=1.0, side_gap_mm=0.5)
    for path in sorted((REPOSITORY / "designs" / "calibration").glob("pico2*.json")):
        design, changes = compensate_design(calibration_design(path.name), compensation)
        assert changes, path.name
        issues = validate_design_and_parts(
            design_type=design["type"],
            parameters=design["parameters"],
            parts=generate_parts(design),
            printer_profile=printer,
        )
        assert not [issue for issue in issues if issue.severity == "error"], path.name


def test_a_fit_left_to_its_fastener_is_refused():
    design = {"type": "pico2_mount_coupon", "parameters": {}}

    with pytest.raises(ValueError, match="mounting_hole_clearance_mm is left"):
        compensate_design(design, Compensation(hole_mm=0.2))
    # Without a hole figure, there is nothing to refuse.
    assert compensate_design(design, Compensation(side_gap_mm=0.1)) == (design, [])


def test_no_measuring_coupon_in_the_catalog_takes_compensation():
    from zcad.cli import read_design

    catalog = json.loads(
        (REPOSITORY / "designs/validation-catalog.example.json").read_text()
    )
    maximal = Compensation(hole_mm=1.0, side_gap_mm=0.5)
    measuring = {
        "tolerance_coupon",
        "fit_coupon",
        "display_window_coupon",
        "insert_boss_coupon",
    }
    assert not measuring & COMPENSATED_TYPES
    for name in catalog["designs"]:
        design = read_design(REPOSITORY / "designs" / name)
        _, changes = compensate_design(design, maximal)
        assert bool(changes) == (design["type"] in COMPENSATED_TYPES), name


def test_a_board_display_design_takes_it_through_its_policy():
    from zcad.cli import generate_parts, read_design

    path = REPOSITORY / "designs/board-display/pico2-oled.example.json"
    design = read_design(path)
    compensation = Compensation(hole_mm=0.2, side_gap_mm=0.1)

    compensated, changes = compensate_design(design, compensation)

    policy, expected = compensate_board_display(
        BoardDisplayEnclosureParameters(label="PICO2_OLED"), compensation
    )
    assert changes == expected
    assert compensated["parameters"]["policy"] == {
        "hole_compensation_mm": 0.2,
        "internal_clearance_mm": 2.1,
        "connector_cutout_clearance_mm": 0.6,
        "display_window_clearance_mm": 0.6,
    }
    assert design["parameters"]["policy"] == {}
    built = build_board_display_enclosure_result(
        parse_board_display_design(json.loads(path.read_text())), policy
    ).parts
    assert {
        name: round(part.val().Volume(), 3)
        for name, part in generate_parts(compensated).items()
    } == {name: round(part.val().Volume(), 3) for name, part in built.items()}

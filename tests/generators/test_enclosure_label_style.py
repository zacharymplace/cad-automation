"""An enclosure lid's label: raised by default, or cut in so the lid's top is
flat and it prints face down."""

from pathlib import Path

import pytest
from zcad_core.printing.bed import MINIMUM_BED_SHARE, bed_contact, laid_flat

from zcad.cli import generate_parts, read_design
from zcad.generators.board_display_enclosure import BoardDisplayEnclosureParameters
from zcad.generators.enclosure import EnclosureParameters, build_enclosure
from zcad.slice_catalog import solid

REPOSITORY = Path(__file__).parents[2]
SIZE = {"width": 80.0, "depth": 55.0, "height": 30.0}


def box(**changes):
    return EnclosureParameters(**SIZE, **changes)


def lid_of(parameters):
    return solid(build_enclosure(parameters)["lid"])


def test_a_label_is_embossed_unless_asked_otherwise():
    assert box().label_style == "embossed"
    raised = lid_of(box()).BoundingBox()
    cut = lid_of(box(label_style="engraved")).BoundingBox()

    assert raised.zmax == pytest.approx(cut.zmax + 0.6)


def test_an_engraved_label_leaves_the_lid_top_flat():
    lid = lid_of(box(label_style="engraved"))
    top = lid.BoundingBox().zmax
    upward = {
        round(face.Center().z, 3) for face in lid.Faces() if face.normalAt().z > 0.999
    }

    assert top == pytest.approx(box().lid_thickness / 2)
    # The plate's top and the letters' floors, 0.6 mm below it.
    assert max(upward) == pytest.approx(top)
    assert round(top - 0.6, 3) in upward


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"label_style": "stamped"}, "label_style must be one of"),
        (
            {"label_style": "engraved", "label_height": 3.0},
            "engraved label_height must be less than lid_thickness",
        ),
    ],
)
def test_a_label_style_is_checked(changes, message):
    with pytest.raises(ValueError, match=message):
        box(**changes).validate()


def test_a_board_display_lid_is_engraved_and_prints_face_down_without_supports():
    assert BoardDisplayEnclosureParameters().label_style == "engraved"
    path = REPOSITORY / "designs/board-display/pico2-oled.example.json"
    lid = solid(generate_parts(read_design(path))["lid"])

    contact = bed_contact(laid_flat(lid))

    assert contact.on_bed_mm2 / contact.footprint_mm2 >= MINIMUM_BED_SHARE

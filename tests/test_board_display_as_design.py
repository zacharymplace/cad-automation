"""A board-display design builds through read_design and generate_parts, so
every command that builds designs (the catalogs, slice-catalog, the print
day) builds it as zcad design build does."""

import json
from pathlib import Path

import pytest

from zcad.cli import generate_parts, main, read_design
from zcad.designs import load_board_display_design
from zcad.generators.board_display_enclosure import (
    BoardDisplayEnclosureParameters,
    build_board_display_enclosure,
)

REPOSITORY = Path(__file__).parents[1]
PICO2 = REPOSITORY / "designs/board-display/pico2-oled.example.json"


def volumes(parts):
    return {name: round(part.val().Volume(), 3) for name, part in parts.items()}


def test_a_board_display_design_reads_as_a_design_like_any_other():
    design = read_design(PICO2)

    assert design["name"] == "pico2-oled"
    assert design["type"] == "board_display_enclosure"
    assert design["parameters"]["product"] == "PICO2_OLED"
    assert design["parameters"]["design"] == json.loads(PICO2.read_text())
    assert design["parameters"]["policy"] == {}


def test_it_builds_the_parts_zcad_design_build_makes():
    parsed = load_board_display_design(PICO2)
    expected = build_board_display_enclosure(
        parsed, BoardDisplayEnclosureParameters(label=parsed.product)
    )

    assert volumes(generate_parts(read_design(PICO2))) == volumes(expected)


def test_a_bad_board_display_design_is_refused_when_read(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"schema_version": "1", "product": "NO_SUCH_BOARD"}))

    with pytest.raises((KeyError, ValueError)):
        read_design(path)


def test_design_build_refuses_a_design_that_is_not_board_display(monkeypatch):
    tray = REPOSITORY / "designs/example-tray.json"
    monkeypatch.setattr("sys.argv", ["zcad", "design", "build", str(tray)])

    with pytest.raises(SystemExit, match="is not a board-display design"):
        main()

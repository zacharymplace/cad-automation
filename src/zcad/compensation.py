"""A zcad-core compensation profile, applied to the fits this repository models.

zcad-core pools the measured trials for one printer and material into a
compensation profile (profiles/compensation/<printer>-<material>.json in the
zcad-core checkout). Two of its figures change a fit modelled here:

- ``hole_shortfall_mm``, how much smaller a hole prints than modelled,
  measured on heat-set insert pockets and screw holes, is added to every
  hole's diameter, clamped as zcad-core's enclosure builds clamp it;
- ``side_gap_shortfall_mm``, how far a printed wall grows into the gap around
  a part that is not printed (a board, a connector, a display), is added to
  each side of such a clearance. A side is half a diameter, so it is clamped
  to half the hole's range.

A gap between two printed parts (a lid, a snap clip, a rail) is left alone:
its figure is a joint profile's, which zcad-core's joint coupons measure.
Nothing changes without a profile. A build that applies one writes
<design>.compensation.json beside its parts: the profile's id, version, path
and hash, the two figures used, every size it changed, from and to, and the
parts built with them.
"""

import json
from dataclasses import MISSING, dataclass, fields, replace
from pathlib import Path

from zcad_core.features.enclosure_model import HOLE_COMPENSATION_RANGE_MM
from zcad_core.profiles import load_compensation_profile

from zcad.generators.board_display_enclosure import BoardDisplayEnclosureParameters
from zcad.generators.calibration.pico2_enclosure_fit import (
    Pico2EnclosureFitParameters,
)
from zcad.generators.calibration.pico2_mount_coupon import Pico2MountCouponParameters
from zcad.generators.enclosure import EnclosureParameters

SIDE_GAP_RANGE_MM = tuple(bound / 2 for bound in HOLE_COMPENSATION_RANGE_MM)

# A board-display enclosure's clearances around parts that are not printed.
BOARD_DISPLAY_SIDE_GAPS = (
    "internal_clearance_mm",
    "connector_cutout_clearance_mm",
    "display_window_clearance_mm",
)


@dataclass(frozen=True)
class Fit:
    """A parameter that sizes a fit: the figure it takes, and how many times.

    A diameter takes the hole figure once. A clearance on each side of a part
    that is not printed takes the side gap once; one added once across a whole
    opening (both its sides) takes it twice."""

    figure: str
    times: int = 1


# The fits each design type's parameters model, with the class that gives a
# parameter's default when a design leaves it out. A dotted name is a field of
# a nested object, compensated only when the design has that object. A type
# that is not here (a coupon, which measures, among others) has none.
DESIGN_FITS = {
    "enclosure": (EnclosureParameters, {"mounting_hole_diameter": Fit("hole")}),
    # The Pico 2 fit tests check the enclosure as it will be built, so they
    # take what the enclosure takes. The lid and clip gaps are printed against
    # printed; the USB opening's height and the clip's drop are vertical, which
    # the side gap does not measure; the board-to-display gap is between two
    # parts that are not printed.
    "pico2_enclosure_fit": (
        Pico2EnclosureFitParameters,
        {
            "mounting_hole_clearance_mm": Fit("hole"),
            "board_clearance_mm": Fit("side_gap"),
            "display_module_clearance_mm": Fit("side_gap"),
            "display_window_clearance_mm": Fit("side_gap"),
            "retention_clearance_mm": Fit("side_gap"),
            "usb_width_clearance_mm": Fit("side_gap", times=2),
            "usb_plug.clearance_mm": Fit("side_gap"),
        },
    ),
    "pico2_mount_coupon": (
        Pico2MountCouponParameters,
        {"mounting_hole_clearance_mm": Fit("hole")},
    ),
}


@dataclass(frozen=True)
class Compensation:
    """What a profile adds to a hole's diameter and to each side of a gap."""

    hole_mm: float = 0.0
    side_gap_mm: float = 0.0
    profile: dict | None = None

    def summary(self):
        """The profile and the two figures taken from it."""
        return {
            "profile": self.profile,
            "hole_mm": self.hole_mm,
            "side_gap_mm": self.side_gap_mm,
        }

    def record(self, changes):
        """What a build that applied this records in its metadata."""
        return {**self.summary(), "changes": changes}


def clamped(value, bounds):
    low, high = bounds
    return round(min(max(value, low), high), 2)


def load_compensation(path, *, printer_profile, material_profile):
    """The compensation a zcad-core profile gives for a build on
    ``printer_profile`` in ``material_profile``. Refused if the profile was
    measured on another printer or material, names none, or has neither a
    hole nor a side-gap figure: one printer's or material's shortfalls say
    nothing about another's."""
    profile = load_compensation_profile(Path(path))
    for what, field, build_profile in (
        ("printer", "printer_profile_id", printer_profile),
        ("material", "material_profile_id", material_profile),
    ):
        measured = profile.payload.get(field)
        wanted = build_profile["profile_id"]
        if measured is None:
            raise ValueError(
                f"{path} names no {what}, so it cannot be matched to {wanted}"
            )
        if measured != wanted:
            raise ValueError(
                f"{path} was measured with {what} {measured}, but this build is "
                f"for {wanted}; pass --{what}-profile for {measured}"
            )
    hole = profile.mean("hole_shortfall_mm")
    side_gap = profile.mean("side_gap_shortfall_mm")
    if hole is None and side_gap is None:
        raise ValueError(f"{path} has neither a hole nor a side-gap figure")
    return Compensation(
        hole_mm=0.0 if hole is None else clamped(hole, HOLE_COMPENSATION_RANGE_MM),
        side_gap_mm=(0.0 if side_gap is None else clamped(side_gap, SIDE_GAP_RANGE_MM)),
        profile=profile.reference(),
    )


def load_compensation_for_slicer(path, *, printer_profile, slicer_profile):
    """The compensation for parts sliced with ``slicer_profile`` on
    ``printer_profile``: the material is the one the slicer profile prints."""
    material = slicer_profile.get("material_profile_id")
    if material is None:
        raise ValueError(
            f"Slicer profile {slicer_profile.get('profile_id')} names no material, "
            "so a compensation profile cannot be matched to it"
        )
    return load_compensation(
        path,
        printer_profile=printer_profile,
        material_profile={"profile_id": material},
    )


def change(name, before, after):
    return {"parameter": name, "from": before, "to": after}


def compensate_board_display(policy, compensation):
    """A board-display enclosure policy with the compensation applied, and the
    sizes it changed. Holes take it through the policy's hole_compensation_mm,
    which every hole the enclosure models adds; the clearances around the
    board, its connector and its display grow by the side gap."""
    updates, changes = {}, []
    if compensation.hole_mm:
        before = policy.hole_compensation_mm
        updates["hole_compensation_mm"] = round(before + compensation.hole_mm, 3)
        changes.append(
            change("hole_compensation_mm", before, updates["hole_compensation_mm"])
        )
    if compensation.side_gap_mm:
        for name in BOARD_DISPLAY_SIDE_GAPS:
            before = getattr(policy, name)
            updates[name] = max(0.0, round(before + compensation.side_gap_mm, 3))
            changes.append(change(name, before, updates[name]))
    return replace(policy, **updates), changes


# Every design type a profile can change: those above, and board-display
# designs, which take it through their enclosure policy.
COMPENSATED_TYPES = frozenset({*DESIGN_FITS, "board_display_enclosure"})


def default_of(parameters_class, name):
    for field in fields(parameters_class):
        if field.name == name and field.default is not MISSING:
            return field.default
    return None


def compensate_design(design, compensation):
    """A design whose parameters model fits, with the compensation applied to
    them, and the sizes it changed; any other design as it is. A fit left to
    a default of None (worked out later, from a fastener) is refused: there is
    no size to add to. A board-display design takes it through the policy it
    is built under."""
    if design["type"] == "board_display_enclosure":
        parameters = design["parameters"]
        policy, changes = compensate_board_display(
            BoardDisplayEnclosureParameters(
                label=parameters["product"], **parameters["policy"]
            ),
            compensation,
        )
        updated = dict(parameters["policy"])
        for entry in changes:
            updated[entry["parameter"]] = getattr(policy, entry["parameter"])
        return {**design, "parameters": {**parameters, "policy": updated}}, changes
    if design["type"] not in DESIGN_FITS:
        return design, []
    parameters_class, design_fits = DESIGN_FITS[design["type"]]
    amounts = {"hole": compensation.hole_mm, "side_gap": compensation.side_gap_mm}
    parameters = dict(design["parameters"])
    changes = []
    for name, fit in design_fits.items():
        amount = amounts[fit.figure] * fit.times
        if not amount:
            continue
        holder, key = parameters, name
        if "." in name:
            outer, key = name.split(".", 1)
            if not isinstance(parameters.get(outer), dict):
                continue
            holder = parameters[outer] = dict(parameters[outer])
            before = holder.get(key)
        else:
            before = holder.get(key, default_of(parameters_class, key))
        if before is None:
            raise ValueError(
                f"{name} is left to be worked out, so there is no size to "
                "compensate; give it a value"
            )
        holder[key] = max(0.0, round(before + amount, 3))
        changes.append(change(name, before, holder[key]))
    return {**design, "parameters": parameters}, changes


def write_compensation_record(output_directory, result, record):
    """Write what a build's compensation changed beside the parts it built.
    A build without one removes any record an earlier build left there, so a
    record never describes parts it did not build."""
    path = Path(output_directory) / f"{result.design_name}.compensation.json"
    if record is None:
        path.unlink(missing_ok=True)
        return None
    document = {
        "design": result.design_name,
        **record,
        "parts": [part.stem for part in result.parts],
    }
    path.write_text(json.dumps(document, indent=2) + "\n")
    return path

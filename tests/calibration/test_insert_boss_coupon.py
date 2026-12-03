"""Tests for insert-boss calibration coupon."""

import cadquery as cq
import pytest

from zcad.generators.calibration.insert_boss_coupon import (
    InsertBossCouponParameters,
    build_insert_boss_coupon,
)


def test_coupon_is_valid() -> None:
    model = build_insert_boss_coupon(
        InsertBossCouponParameters(),
    )

    solid = model.val()

    assert isinstance(model, cq.Workplane)
    assert solid.isValid()
    assert solid.Volume() > 0
    assert solid.BoundingBox().xlen == pytest.approx(120.0)


def test_bosses_and_labels_are_joined_to_the_base() -> None:
    """The coupon is one solid on the bed: its bosses and labels stand on the
    base rather than floating over it, which a slicer refuses."""
    solid = build_insert_boss_coupon(InsertBossCouponParameters()).val()

    assert len(solid.Solids()) == 1
    assert solid.BoundingBox().zmin == pytest.approx(0.0)

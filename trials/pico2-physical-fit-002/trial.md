# Pico 2 Physical Fit Trial 002

## Purpose

Validate the Pico 2 board-display enclosure product, as `zcad design build`
makes it, through one controlled physical print and fit review. Supersedes
trial 001, which printed a frozen package from the older fit-test generator.

## Source evidence

- designs/board-display/pico2-oled.example.json
- src/zcad/generators/board_display_enclosure.py
- src/zcad/fastening/printed_standoff.py

## Required observations

- slicer profile
- material
- layer height
- compensation profile (none, or its id and version)
- body print result
- lid print result (it prints face down)
- label legibility (engraved, printed against the bed)
- body-to-lid fit
- Pico 2 seating on the printed standoffs
- standoff screw fit
- display window alignment and clearance
- USB connector cutout alignment
- visible defects
- dimensional or fit deviations

## Decision

Pending physical test.

Allowed outcomes:

- accept
- revise
- reject

## Boundary

No production-readiness claim is permitted from this trial.

A successful result proves only the tested configuration,
printer, material, slicer settings, compensation profile, and
physical sample.

Lid and standoff fits are printed against printed or against
hardware; a pass on one printer and material says nothing about
another.

# Z$ CAD Automation

Code-driven parametric CAD built with Python and CadQuery.

## Operating model

1. Put design parameters in `designs/*.json`.
2. Run the `zcad` command.
3. Validate the generated solid.
4. Export STEP and STL files.
5. Print only the smallest useful fit test first.

## Setup

Clone [zcad-core](https://github.com/zacharymplace/zcad-core) beside this repository
(`dev/zcad-core` next to `dev/cad-automation`), then:

```bash
./scripts/bootstrap-dev.sh
source .venv/bin/activate
```

The script makes `.venv` if it is missing (with uv when it is installed, otherwise
`python3 -m venv`) and installs zcad-core and this package, both editable, at the
versions pinned in zcad-core's `constraints.txt`. See
[docs/architecture.md](docs/architecture.md) for why zcad-core comes from a local
checkout.

## Generate a design

```bash
zcad designs/example-tray.json
```

A board-display enclosure (`designs/board-display/*.json`: a registered board and
display, with `schema_version` and `product` in place of `type`) builds the same
way. It makes the same parts as `zcad design build`, so it can go anywhere a design
can: the validation catalog, `slice-catalog`, or a trial on the print day. Its lid's
label is engraved rather than raised, so the lid's top is flat and it slices face
down without supports. (The XIAO lid's large display window puts it just under
zcad-core's bed-contact line, so it is sliced with supports allowed, but lying
flat it has no overhang and Bambu builds none.)
An `enclosure` design's label stays raised unless it sets `"label_style":
"engraved"`.

## Validate

Quick checks while working:

```bash
ruff check .
ruff format --check .
pytest
```

Ruff skips `designs/` (standalone design scripts) and `evidence/` (frozen,
hash-bound output). The full local gate, which also runs zcad-core's tests, the
package-boundary check, the viewer and both validation catalogs, takes about 25
minutes and writes a receipt outside the repository:

```bash
.venv/bin/python -m zcad.local_ci --output-parent ~/Downloads/zcad-ci-reports
```

See [designs/local-ci.md](designs/local-ci.md). GitHub only stores the source;
nothing runs there.

## Compensate for a printer

zcad-core pools measured coupon trials for one printer and material into a
compensation profile (`profiles/compensation/<printer>-<material>.json` in the
zcad-core checkout). None exists until zcad-core's coupon trials for that printer
and material are measured. Give one to a build, with the printer it was measured
on, and the enclosure is modelled for that printer:

```bash
zcad design build designs/board-display/pico2-oled.example.json \
  --printer-profile profiles/printers/bambu-lab-a1-mini.json \
  --compensation-profile ../zcad-core/profiles/compensation/bambu-lab-a1-mini-petg.json
zcad designs/electronics/default-enclosure.json \
  --printer-profile profiles/printers/bambu-lab-a1-mini.json \
  --compensation-profile ../zcad-core/profiles/compensation/bambu-lab-a1-mini-petg.json
```

A profile measured on a printer other than the build's `--printer-profile` is
refused, including the default `default-fdm`. So is one measured in a material
other than `--material-profile` (default PETG), and one that names no printer or
material: one printer's or material's shortfalls say nothing about another's.

- The profile's hole shortfall is added to every hole: screw holes, printed
  standoff holes, heat-set insert pockets and their pilots. An insert boss keeps
  its outside diameter. It is clamped to zcad-core's range, −0.2 to 1.0 mm.
- Its side-gap figure is added to each side of a clearance around a part that is
  not printed. On a board-display enclosure that means the board, its connector
  cutout and its display window. A side is half a diameter, so this figure is
  clamped to −0.1 to 0.5 mm.
- Gaps between two printed parts (a lid, a snap clip) are left alone. Their figure
  belongs to a joint profile, not this one.
- The Pico 2 fit tests (`pico2_enclosure_fit` and `pico2_mount_coupon` in
  `designs/calibration/`) check the enclosure as it will be built, so they take
  the same figures:
  - holes: the mounting-hole clearance;
  - side gaps: the board, display module, display window and clip-retainer
    clearances, and the USB plug's clearance;
  - twice the side gap: the USB width clearance, which is added once across the
    whole opening.

  The USB opening's height and the clips' drop are vertical, which the side gap
  doesn't measure, so they're left alone. A fit test whose hole clearance is left
  to its fastener is refused, since it has no size to add to.
- The coupons that measure (`tolerance_coupon`, `fit_coupon`,
  `display_window_coupon`, `insert_boss_coupon`) are never compensated.

The build prints each size it changed, from and to. It writes
`<design>.compensation.json` beside the parts, recording the profile's id,
version, path and SHA-256, the figures used, the changes and the parts. A
board-display enclosure's fit checks expect the compensated sizes; the Pico 2
fit tests have no feature checks of their own. A build without a profile changes
nothing and removes any record an earlier build left in that folder.

`slice-catalog` and the print day take a profile too (see below). `verify-fit`,
`analyze` and bundles still build as modelled.

## Slice for a printer

Slice every catalog design for a Bambu Lab printer with Bambu Studio (installed
in `/Applications`), and get each one's print time, filament and supports. For
the A1 mini (180 mm bed):

```bash
zcad slice-catalog designs/validation-catalog.example.json \
  --printer-profile profiles/printers/bambu-lab-a1-mini.json \
  --slicer-profile profiles/slicers/bambu-studio-a1-mini-petg-catalog.json \
  --output ~/Downloads/zcad-slices-a1-mini
```

For the A1 (256 mm bed), use `profiles/printers/bambu-lab-a1.json` and
`profiles/slicers/bambu-studio-a1-petg-catalog.json`. Every catalog design fits
the A1; ten are too big for the A1 mini.

Each part is exported as usual and sliced on its own plate, as modelled. A part
with less than half its footprint on the bed is turned onto a better face, or
sliced with supports from the build plate when no face is better. Bambu then
builds support only under a real overhang. A part counts as supported (in the
text report, and on the print-day page) only if it got some: each part's
`supports_built` in `slice-report.json` records that, and `supports` records
that it was allowed. A design too big for the bed is listed as `TOO_BIG` and
not sliced. `--design PATH` (repeatable)
slices only those catalog entries. The output folder holds the exports, each
part's G-code and `slice-summary.json`, and `slice-report.json` for the whole
run. The full catalog takes about five minutes.

`--compensation-profile PATH` builds each design that takes it compensated, as
the build commands do. The profile must be measured on the `--printer-profile`
printer with the material the slicer profile prints. `slice-report.json` names
the profile, each compensated design lists what changed (and is marked
"compensated" in the text report), and its `export/` folder holds its
`<design>.compensation.json`.

## Print day

```bash
zcad print-day
```

Slices every open trial in `trials/` (a `trial.md` whose decision is still
"Pending") for the A1 mini and writes `print-day/index.html`: the plates in print
order (coupons first, then shortest first) with each one's time, filament,
supports and G-code, and a checklist per trial from its required observations and
allowed outcomes. A trial prints the design (a board-display design included) or
evidence package its source evidence names. Answers are kept in the browser; Copy
answers gives them as JSON. What a person knows that no record does goes in `print-notes.json` beside
the trial (`watch`, `have`, `optional`, `after`). Pass `--printer-profile` and
`--slicer-profile` for the A1. A trial that cannot go on the sheet is listed with
why.

zcad-core's prints go on the sheet too: every zcad-core design whose latest trial
is open and whose slice is ready, as zcad-core's own `scripts/build-print-day.py`
finds them in the zcad-core checkout (`--core` for another checkout, `--no-core`
to leave them off). Fixtures, enclosures, Gridfinity parts, calibration and joint
coupons and boats each get their card from that data: checks as Pass or Fail (a
coupon's tongues and a boat's bridges and marks can be skipped), measurements as
readings in mm, a joint coupon's rungs, a Gridfinity part's fit, and the
disposition choices zcad-core takes. Coupons and boats print first. A print
sliced for another printer, and every design zcad-core leaves off, is listed with
why. The page lists everything ready; choose what goes on the bed.

`--compensation-profile PATH` builds every trial that prints a design
compensated, matched to the printer and the slicer profile's material as
`slice-catalog` matches it. Each trial card says what changed, or that nothing on
it takes the profile. A trial that prints an evidence package says it isn't
compensated, because its parts are frozen. zcad-core's prints are sliced by
zcad-core and aren't touched. The page's footer and `print-day.json` name the
profile, and Copy answers includes it.

After the print day, save the copied answers to a file and record them:

```bash
zcad record-trial answers.json
```

Each trial with an outcome gets `result.json` (its observations, outcome, notes,
the plates printed, and the printer, slicer profile and commit of the page, plus
the compensation profile it was printed with and what that changed on it, or
null), and
its `trial.md` decision changes from "Pending" to the outcome and date, so it
leaves the next print day. Nothing is recorded if any trial's answers are
incomplete, name an outcome the trial does not allow, or answer an observation
it does not ask for; a trial with no outcome yet is skipped.

zcad-core's prints are recorded by zcad-core, not here. For each one answered,
record-trial writes the answer document zcad-core's `scripts/record-print-day.py`
reads into `answers-zcad-core/` beside the answers file (`--core-answers` for
another folder), asks that script for its `--dry-run` plan (what it will record,
and what it will skip and why; nothing is written), and prints the command that
records them, to run in the zcad-core checkout. An answer of the wrong shape (a
reading that is not a positive number, a rung read with only some of its
readings) stops the whole recording; whether an answer is finished is
zcad-core's to say.

## Outputs

Generated manufacturing files are written to `exports/`.

- `STEP` is the authoritative exchange format.
- `STL` is the derived printing format.
- `JSON` is the authoritative design input.
## Architecture

This repository contains ZCAD product generators and CLI orchestration.
Reusable CAD infrastructure lives in the separate `zcad-core` repository.

See [docs/architecture.md](docs/architecture.md) for ownership boundaries and
local development setup.

Bootstrap both editable packages with:

```bash
./scripts/bootstrap-dev.sh
```


## Bundle export-binding preflight

Before copying each selected part into a gift bundle, the builder checks any
recorded `artifacts` bindings using zcad-core's read-only
`verify_artifact_bindings` API. Both STEP and STL must match their recorded
SHA-256, byte size and the filenames actually being packaged. Missing, malformed,
unsafe, unreadable or mismatched bound artifacts stop publication with a
part-specific error. The local zcad-core checkout must include this verifier
(commit `c3db1bf` or later) when packaging bound exports.

Legacy export metadata without an `artifacts` field remains supported. The bundle
guide explicitly labels those original export bindings **not checked**; existing
bundle-manifest verification still applies. A present but invalid or incomplete
`artifacts` field is an error, not a legacy fallback. This applies to both fresh
builds and reused exports; reused exports still do not establish freshness.

The check runs while original artifacts are siblings, before packaging separates
them into `step/`, `stl/` and `metadata/`. Bundle layout, manifest schema,
producer/consumer provenance and output-path rewriting are unchanged. Input
exports are read-only. Preflight failures retain the diagnostic stage and leave
an existing bundle and ZIP intact; publication rollback behavior is unchanged.
The preflight is not an atomic snapshot of concurrently edited inputs. Byte
identity does not establish authenticity, geometric validity or print suitability.

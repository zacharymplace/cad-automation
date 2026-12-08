# ZCAD Repository Architecture

ZCAD is divided into a reusable engine and a product repository.

## `zcad-core`

Python namespace: `zcad_core`

The core owns product-independent CAD infrastructure:

- reusable modeling features
- assembly data models and validation
- manufacturing-profile loading
- profile-aware validation
- build metadata
- STEP and STL export services

The core follows semantic versioning. `zcad-core` is not on a package index.
`cad-automation` declares `zcad-core>=0.10.0`; its bootstrap explicitly selects a local editable checkout.
Coffee CAD, Mobi Gear, and Workspace CAD are separate Core consumers and are unchanged by this correction.
It needs `zcad-core` 0.10.0 or later, the first
release with `zcad_core.validation.design_report`. The old `>=0.1.1,<0.2` range could not be
installed from any index and no longer matched the code.

## `cad-automation`

Python namespace: `zcad`

The product owns:

- command-line orchestration
- design-file interpretation
- parametric product generators
- enclosure, tray, coupon, and Gridfinity-inspired designs
- product-specific tests and examples

Product generators may use `zcad_core`, but the core must never import `zcad`.

## Local development

The repositories are expected to be sibling directories:

```text
dev/
├── cad-automation/
└── zcad-core/
```

Bootstrap the product environment with:

```bash
./scripts/bootstrap-dev.sh
```

A different core checkout may be selected with:

```bash
ZCAD_CORE_ROOT=/path/to/zcad-core ./scripts/bootstrap-dev.sh
```

`zcad-core` is on GitHub (https://github.com/zacharymplace/zcad-core) but on no package index. A fresh machine clones it beside this repository and runs the bootstrap script, which installs both checkouts editable against zcad-core's `constraints.txt`. The named version requirement avoids conflicting absolute URLs. The explicit editable core input is the local source selection; bootstrap checks both installed editable origins and actual import paths. `python -m zcad.package_boundary` checks the versioned requirement, the core's minimum version, and that the core never imports `zcad`.

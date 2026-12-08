# Optional garden schematic lineage export (pilot)
Default garden-assembly exports are unchanged. Opt-in requires the extracted, frozen VLL-001.2 runtime (Python + Node available) and a persistent operator-owned UUID. The runtime files are pinned by SHA-256; only the verified staged copy executes. No new network service or dependency for default exports.
Example from the CAD Automation repository:
```bash
zcad garden-assembly designs/garden-corner.json --output /path/to/new-r1 \
  --lineage-runtime /path/to/VLL-001.2 --lineage-document <document-uuid>
zcad garden-assembly /path/to/revised-layout.json --output /path/to/new-r2 \
  --lineage-runtime /path/to/VLL-001.2 --lineage-document <same-document-uuid> \
  --lineage-parent /path/to/new-r1
```
Use the same logical document UUID across revisions. The parent directory must be an earlier bound export with matching content hashes. Each revision's new flat companion files are lineage-artifact.svg, lineage-manifest.json, lineage-spec.json and lineage-receipt.json; all are included in report.json's artifact hashes. Existing SVG/STEP/HTML outputs remain separate. No output directory is published if the companion rejects.
Cell names are logical grid-slot identities, not physical objects. Connector sides and directed links are semantic schematic roles. Deleted keys cannot be reintroduced under the current frozen contract, so a later re-addition needs a versioned lifecycle policy not covered by this pilot. Projection excludes paint, text, backdrop, exposed indicators and true STEP topology. Manifest consistency is not authenticated producer authority or physical fit.
Focused tests from this repository with a version-matched environment: set VLL_LINEAGE_RUNTIME to extracted VLL-001.2, then run python -m pytest -q tests/test_garden_lineage.py. Runtime-dependent tests skip when the explicit runtime is absent. This remains opt-in and local until operator approval.

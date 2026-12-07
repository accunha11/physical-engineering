I see the unit issue — ifcopenshell.geom converts mm to m, but the placement values are divided by 1000 (metres per task contract), causing 1000x offset. Let me write a proper clash checker that handles this, and also verify the model structure.

## Deliverables Verified
- `output/solution.py` (failed, 26,439 bytes)
- `output/model.ifc` (failed, 579,406 bytes)
- `output/reconciliation.json` (audited_pass, 3,992 bytes)

## Independent Audit Status (Round 3)
- Overall pass: False | Passed: 0 | Failed: 12
- Auditor summary: Audit incomplete.

<!-- harness_usage: calls=121 in=8,901,710 out=708,568 cached=7,777,536 (87.4%) est_usd=$5.51 -->
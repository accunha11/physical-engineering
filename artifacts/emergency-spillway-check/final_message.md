The memo is complete, valid, and verified through both python-docx and the harness document parser. The deliverable exists on disk at the exact required path.

## Summary

**Deliverable:** `/filesystem/Memo_to_Callaway_Spillway_2026-10-31.docx` — a valid Microsoft Word 2007+ file (44 KB, 57 paragraphs, header table), dated 10/31/2026, To: Callaway, From: Project Manager (for signature).

**What I read and integrated** (all eight named records + the Phase 3 first-review letter that actually carries the spillway G-4): the C-9 detail/storage table and C-6 basin plan, the QA/QC checklist, the Master Drainage Study (Table 4-1, Sections 3.1/5/7.3, Appendices B/C/D), the Storm Drain HGL, Hydrology, and Preliminary Detention worksheets, the Phase 2 comments (G-3 freeboard precedent), and the FCD acceptance letter. Full extraction notes are in `/tmp/ple_work_notes.md`; Python results in `/tmp/solved_results.json`.

**Python hydraulic calculations performed (no intermediate rounding):**
- Spillway capacity Q = C·L·H³⁄² with C = 3.0 ft¹⁄²/s, L = 20 ft → 35.1397 cfs at max head H = 0.7000 ft; 0.0000 cfs under the 100-year (spillway inactive).
- Freeboard check: crest-to-berm = 0.7000 ft < 1.0 ft CCRFCD minimum → **FAILS** (geometric, independent of weir coefficient).
- Apron: toe velocity = 19.9820 ft/s; loose-riprap Isbash D50 = 31.31 in (high turb) / 23.01 in (moderate) vs. 12 in as-drawn; hydraulic jump length 8.6003 ft < 15 ft apron (adequate if tailwater ≥ 1.4334 ft).

**The four committed dispositions in the memo:**
1. **G-4 answerable from C-9 today? — No.** The sheet has geometry only (no sizing calc, no spillway freeboard dimensioning, no apron sizing); QA/QC confirms the gap; the master study routed only the 100-year so the spillway design flow isn't in the record. The freeboard check that *can* be run FAILS, so the spillway doesn't hold up as drawn.
2. **Amendment triggered? — No, with one caveat.** Provided the revision stays keyed to the accepted study (6.4 ac-ft, 42% impervious, 40.0 ac, WSEL 2,857.91 ft, 78 cfs cap). The preliminary detention worksheet (65%, 66.5 ac, 8.1 ac-ft, 6.0 cfs) must **not** be imported or it changes the allocation/tributary assumptions and triggers a formal CCRFCD amendment.
3. **What C-9 must add:** the Q=CLH³⁄² capacity calc + a spillway-design-storm routing; dimensioned emergency-spillway freeboard (raise berm, correct the erroneous "0.71 ft" callout to 0.59 ft); a dimensioned spillway section; apron/riprap sizing (toe velocity 19.98 ft/s, Isbash/HEC-14 D50, end sill, SD-402 reference); and basin notes (design storm/flow, non-activation under 100-year, freeboard check, overflow path, HOA maintenance).
4. **Where overflow ends up:** over the east berm via the grouted-riprap apron to grade 2,853.00 ft, into the open swale in Common-Area Parcel "E," and to the **Windmill Lane street gutter** (public ROW) — not the SW 30-in RCP outfall to the regional facility; the Parcel E swale and gutter capacity must be verified with the County.

Every numeric value carries explicit units and names its source record; intermediate values are carried at full precision.

## Deliverables Verified
- `/filesystem/Memo_to_Callaway_Spillway_2026-10-31.docx` (audited_pass, 44,000 bytes)

## Independent Audit Status (Round 1)
- Overall pass: True | Passed: 17 | Failed: 0
- Auditor summary: PASS — The memo at /filesystem/Memo_to_Callaway_Spillway_2026-10-31.docx is a valid python-docx engineering memorandum (44,000 bytes, 57 paragraphs, 1 table) that fully satisfies all 13 hard constraints and 4 soft constraints. 

INDEPENDENT VERIFICATION APPROACH: (1) Physically opened all 9 source documents and cross-checked every cited value; (2) Independently recomputed all 17 hydraulic calculation values from first principles (broad-crested weir Q=CLH^1.5, energy equation, Isbash riprap, hydraulic jump conjugate depth) with exact match to <0.001 tolerance; (3) Ran the executor's Python script and confirmed it produces the same results; (4) Regex-scanned the memo for units, citations, precision, placeholder defects, and disposition phrasing.

KEY FINDINGS VERIFIED AGAINST SOURCE DOCUMENTS:
- C-9 spillway geometry (crest 2,858.50 ft, WSEL 2,857.91 ft, berm 2,859.20 ft, weir L=20 ft, apron 15 ft × 20 ft, D50=12 in) confirmed from improvement plans.
- Master Drainage Study Appendix D-2 stage/storage/discharge table (6.40 ac-ft @ 2,857.91 ft, 7.12 ac-ft @ 2,858.50 ft, 8.02 ac-ft @ 2,859.20 ft; outflows 27.9/41.5 cfs) confirmed exactly.
- Freeboard failure: crest-to-berm = 0.70 ft < 1

<!-- harness_usage: calls=24 in=1,050,975 out=135,699 cached=773,824 (73.6%) est_usd=$0.97 -->
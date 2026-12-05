The note is written, on disk at the exact required path, and verified as a valid OOXML Word document. Here is the summary of what I found and put in front of Marguerite.

## Deliverable
**`/filesystem/CFDME-2025-041_resolution_note_revA.docx`** — valid .docx (47 paragraphs, 3 tables), built only from files already on the file server (no new simulation run).

## Answers in the note (all with source citations and SI units)

**1. Plume resolution index — where it lands (band met):**
The report rests on the **fine (reporting) grid**: **D*/dx = 7.5**, with plume length scale **D* = 3.76 m** (recomputed 3.74 m) and cell size **dx = 0.5 m**. **D*/dx sits inside the 5–10 band (MET)**, and **Pope resolved-TKE = 84% ≥ 80% (MET)**. D* comes from Q̇ = 30.1 MW, ρ∞ = 1.204 kg/m³, c_p = 1005 J/(kg·K), T∞ = 293.15 K, g = 9.81 m/s². (The fire-source refinement zone is 2 levels finer, so 7.5 is a conservative lower bound.)

**2. What resolution acceptance rests on / does it need her decision:**
Two independent tests in **QA Verification Standard rev 3 §5** (D*/dx band 5–10; Pope ≥ 80%), either sufficient, both preferred for AHJ/life-safety — both met. **Nothing needs a new decision from Marguerite**: the criterion is her own signed standard, both tests pass with margin, and she already reviewed and concurred the D* and dx at scoping (memo signed 10/08/2025). The open matter is a placement defect, not a judgement.

**3. Resolved-energy figure inside the index region:**
**Yes.** The resolved-energy figure (Pope resolved-TKE = 84%) was evaluated at the centreline probe **z = 0.75·D* = 2.82 m** above the source top — within one D* and inside the 5.4 m flame, i.e. inside the buoyancy-dominated region the index describes, satisfying §5.2. The averaging window (~28 puffing cycles at t ≥ 8 s) also meets §5.2.

**4. Ambient values vs site / what site conditions do:**
**No** — the ambient values (20 °C, ρ = 1.204 kg/m³) are explicitly "standard reference-atmosphere," not the Avra Valley site (35–42 °C, RH 10–25%, desert elevation). Site temperature alone is **neutral** to D* (ρ·T = P/R is constant at constant pressure). Site elevation (lower pressure) nudges D* up ~3–4% → D*/dx ≈ 7.8, **still in band**. The acceptance is robust to the mismatch.

**5. Can the item close / what settles it:**
**Not on rev B as written** — rev B puts D*/dx and Pope in Appendix C with only a §6.3 cross-reference, and §6.1 carries a RANS-template three-grid table as the verification body; both are exactly what QA Verification Standard rev 3 §6 prohibits. **What settles it (no re-run):** state Q̇, D*, dx, D*/dx, and Pope resolved-TKE (with probe location and averaging window) in the §6 Verification body, and relabel the three-grid table as a sensitivity study in an appendix. The numerics and the band are already settled by the data on the file server — only the report's placement of that evidence is outstanding.

## Deliverables Verified
- `/filesystem/CFDME-2025-041_resolution_note_revA.docx` (audited_pass, 42,326 bytes)

## Independent Audit Status (Round 1)
- Overall pass: True | Passed: 10 | Failed: 0
- Auditor summary: AUDITED PASS. The deliverable /filesystem/CFDME-2025-041_resolution_note_revA.docx is a valid OOXML Word document (42,326 bytes, 91 paragraphs, 3 tables) that satisfies all 10 hard constraints and all 5 PE rubric gates. The note is a disposition memo from Gordon Selby, PE (AZ PE #48213) to Marguerite Falk, PE (AZ PE #42798) addressing peer-review checklist item #4 (resolution basis) for the Ocotillo WUI Phase 1 Report rev B.

KEY VERIFIED FINDINGS:
1. Plume resolution index: D*/dx = 7.5 (D* = 3.76 m reported / 3.74 m independently recomputed, dx = 0.5 m fine-grid background), band 5-10 MET per QA-VS rev 3 §5.1.
2. Pope resolved-TKE: 84% ≥ 80% criterion MET per QA-VS rev 3 §5.2.
3. Resolution acceptance basis: QA-VS rev 3 §5 (both criteria met with margin). No decision needed from Marguerite — her own signed standard governs, both tests pass, and she concurred D* and dx at scoping (memo signed 10/08/2025).
4. Resolved-energy figure (Pope 84%) was evaluated at 0.75·D* centreline probe (z = 2.82 m), inside the buoyancy-dominated plume core, satisfying §5.2 probe-location requirement.
5. Ambient values behind D* are standard reference-atmosphere (ρ_∞ = 1.204 kg/m³, T_∞ = 293.15 K), NOT

<!-- harness_usage: calls=27 in=982,301 out=73,560 cached=773,184 (78.7%) est_usd=$0.66 -->
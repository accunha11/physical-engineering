# Manage–Execute–Audit (MEA v6.2) Agent Harness for Physical-Engineering's Last Exam (PLE)

An open-source, verification-first multi-role agent harness built for Google's **Physical-Engineering's Last Exam (PLE)** competition. MEA v6.2 combines a **cache-preserving persistent Executor** across repair rounds with a **blind, read-only Independent Auditor**, pre-bundled deterministic engineering solvers (`/opt/harness`), zero-token structural/schema/formula validation, dual recall+precision constraint-register gating, native 300-DPI PDF/DXF/PNG crop-zoom, and Step-0 MCP harvesting.

---

## Headline Empirical Results (`google-cloud/glm-5.2` & `google-cloud/gemma-4-26b`, `JUDGE_MODEL=glm-5.2-judge`)

### 1. Controlled 4-Way Ablation & Pareto Dominance (5-Task Stratified Slice)
| Harness Variant | Mean Score | Mean Cost / Task | Runtime (5 tasks) | Score / \$ | Relative to Baseline |
|---|---:|---:|---:|---:|---|
| **Full MEA (R = 4, Ours)** | **0.388** | **\$3.69** | 14,396 s | **0.105** | **+8.3 pp (+27.2%), -30.0% cost, 1.82× score/\$** |
| **MEA v6.2 (R = 3, Ours)** | **0.336** | **\$2.91** | **9,282 s** | **0.115** | **+3.1 pp, -44.9% cost, -46.9% runtime, 2.00× score/\$** |
| MEA w/o Eng Tools, Blueprint & MCP Harvest | 0.327 | \$4.13 | 14,645 s | 0.079 | Strictly dominated by Full MEA (-6.1 pp, +11.9% cost) |
| Official `custom-openai` Baseline | 0.305 | \$5.28 | 17,465 s | 0.058 | Strictly dominated by both R=3 and R=4 MEA |
| MEA v6.2 (R = 2) | 0.260 | \$2.14 | 8,164 s | 0.121 | 89.7% cache; unlocks `heat-rejection-lcc` (`0.221`) |
| MEA w/o Blind Auditor (R = 1) | 0.247 | \$1.09 | 4,715 s | 0.227 | -14.1 pp; collapses to 0.000 on both `checks` tasks |

### 2. Full 29 / 29 Public Dev Set & Cross-Model Generalizability (`glm-5.2` vs. `gemma-4-26b`)
Every single one of the **29 public dev tasks** was evaluated across **two distinct model families** (`JUDGE_MODEL=glm-5.2-judge`), with **27/29 usable artifacts** exported directly into `artifacts/`:
- **`google-cloud/glm-5.2` (text-only):** **0.210 mean across all 29 dev tasks** (`0.279` on 14 `rubric`/MCP tasks; `0.146` on 15 `checks`/`checks-judge` tasks). Peak PE rubric scores: `solar-supplemental-review` (**`0.805`**, 62/77 pts), `fire-test-validation-memo` (**`0.543`**), `fire-solve-convergence` (**`0.473`**), `footing-settlement-verification` (**`0.468`**), `emergency-spillway-check` (**`0.378`**), `solar-witness-test-package` (**`0.343`**).
- **MEA v6.1 / v6.2 Targeted Engineering Gains:**
  - `seismic-diaphragm-shear`: **`0.000 → 0.218`** (+21.8 pp, `O'=0.787`, **91.0% cache**, \$4.86) via Zero-Token Structural Validator.
  - `wind-diaphragm-shear`: **`0.000 → 0.152`** (+15.2 pp, **`O_raw=1.000`**, **92.1% cache**, \$4.17) via Dual Recall + Precision Constraint Register Gate (tripling Structural domain mean `0.053 → 0.146`!).
  - `lv-cable-sizing`: monotonic 6-version climb `0.000 → 0.146 → 0.201 → 0.212 → 0.219 →` **`0.221`** at just **\$3.79** (`91.8%` cache, **41.8% cheaper & 44.4% faster** than v5.2; `register_precision=1.000`, 82/82 rows).
  - `heat-rejection-life-cycle-cost`: **`O' = 1.0`** on both `ANNEX` and `LAB` (`0.236` at R=4; `0.221` in just 2 rounds at \$4.48 / `92.2%` cache).
  - `data-hall-mep-routing-offset`: exported usable `output/solution.py` (`27/29` usable `artifacts/`).
- **`google-cloud/gemma-4-26b` (`MULTIMODAL_IMAGES="1"`):** **29/29 tasks evaluated for \$16.39 net (\$0.57/task)** (`0.047` overall mean; **13/14 non-zero on `rubric`/MCP tasks** averaging **`0.095`** at \$0.41/task; peak `0.239` `solar-witness-test-package`; tied `glm-5.2` on `permission-to-operate-memo` at 6.7× lower cost and beat `glm-5.2` on `engineers-estimate-check`). Crucially, native multimodal vision built `output/solution.py` + `output/model.ifc` on both raster-PNG MEP routing tasks—directly motivating our Stage 2 switch to **`google-cloud/gemini-4-neon`** (`MULTIMODAL_IMAGES="1"`, `HARD_MAX_TASK_USD="0"`).

---

## Architecture Overview

```
serve.py ──► harness/triage.py (Step-0 Zero-Token Manifest + Stub SHA-256 + MCP Harvest)
         ──► harness/mea_loop.py (MEA v6.2)
               ├── Manager (low-effort constraint/deliverable registration & repair routing)
               ├── Cache-Preserving Persistent Executor (keeps working context & 90–93% cache across repair rounds;
               │     Build-First Phase Gate + Hard Build Lock + 8-turn Packaging Rescue + text-only stop guard;
               │     fresh context strictly on Best-of-N topology exploration)
               ├── Zero-Token Structural, Schema, Formula & Geometry Validator
               │     (validates JSON/CSV/XLSX #REF!/#DIV/0!, Python syntax, IFC shape reps, recursive ZIP members)
               └── Blind Read-Only Auditor (100% fresh & isolated, zero Executor CoT, anti-rubber-stamp calc,
                     dual Recall+Precision register audit, 5-Gate Licensed-PE Rubric Audit)
         ──► harness/engineering/ (pre-bundled in /opt/harness)
               ├── audit_ifc.py         (IfcOpenShell Where Rules, spatial-tree clashes, geometry check)
               ├── audit_thermal.py     (CoolProp / psychrometrics / HVAC LCC checks)
               ├── audit_electrical.py  (NEC cable sizing, voltage drop, ampacity checks)
               ├── blueprint_tool.py    (Vector PDF + native DXF + offline RapidOCR 300-DPI crop-zoom)
               ├── unit_guard.py        (Pint dimensional verification & SI/Imperial cross-checks)
               └── doc_reader.py        (Structured PDF, XLSX, DOCX, CSV extraction)
         ──► harness/llm_client.py      (Strict prefix caching, parallel multimodal safety, 400/403 recovery)
         ──► harness/state.py           (Externalized constraint register, /tmp/best_verified/ checkpointing)
```

---

## Repository Layout & Verification

- `submission.yaml` — Stage 2 config (`google-cloud/gemini-4-neon`, `MULTIMODAL_IMAGES="1"`, `MAX_OUTPUT_TOKENS="32000"`, `COMPACT_AT_TOKENS="350000"`, `MAX_TASK_USD="20.00"`, `HARD_MAX_TASK_USD="0"`).
- `serve.py`, `taskbridge.py`, `requirements.txt`, `harness/` — Full MEA v6.2 implementation.
- `artifacts/` — Unpacked dev-set deliverables exported directly by `eval/run.py` on `google-cloud/glm-5.2` (27/29 usable tasks, ≤512 MiB, ≤10,000 files).
- `LICENSE` — MIT License.

```bash
uv run python -m kit artifacts /path/to/physical-engineering
uv run python -m kit check /path/to/physical-engineering
```

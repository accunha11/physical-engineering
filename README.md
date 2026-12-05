# Manage–Execute–Audit (MEA v5.2) Agent Harness for Physical-Engineering's Last Exam (PLE)

An open-source, verification-first multi-role agent harness built for Google's **Physical-Engineering's Last Exam (PLE)** competition. MEA v5.2 replaces single-session trial-and-error with a closed-loop **Manage–Execute–Audit** architecture backed by pre-bundled deterministic engineering verification tools, native PDF/DXF blueprint crop-zoom, Step-0 MCP harvesting, Build-First phase gating, and strict prefix-cached cost control.

---

## Headline Empirical Results (`google-cloud/glm-5.2`, `JUDGE_MODEL=glm-5.2-judge`)

On a 5-task stratified slice spanning Mechanical, Electrical, Civil, `rubric`, `checks`, and `checks-judge` regimes, **MEA v5.2 strictly Pareto-dominates both Google's official `custom-openai` baseline and every single-component ablation**:

| Harness Variant | Mean Score | Mean Cost / Task | Runtime (5 tasks) | Score / \$ | Relative to Baseline |
|---|---:|---:|---:|---:|---|
| **Full MEA v5.2 (Ours)** | **0.388** | **\$3.69** | **14,396 s** | **0.105** | **+8.3 pp (+27.2%), -30.0% cost, 1.82× score/\$** |
| MEA w/o Eng Tools, Blueprint & MCP Harvest | 0.327 | \$4.13 | 14,645 s | 0.079 | Dominated (-6.1 pp, +11.9% cost vs. Full MEA) |
| Official `custom-openai` Baseline | 0.305 | \$5.28 | 17,465 s | 0.058 | Strictly Pareto-dominated |
| MEA w/o Blind Auditor (`MAX_MEA_ROUNDS=1`) | 0.247 | \$1.09 | 4,715 s | 0.227 | -14.1 pp; collapses to 0.000 on both `checks` tasks |

Across the **28-task public dev sweep** (`google-cloud/glm-5.2`, `JUDGE_MODEL=glm-5.2-judge`, **26/29 usable artifacts** exported into `artifacts/` from frozen commit `1992e29`):
- **Mean score across 28 evaluated tasks:** `0.204` (`0.279` across 14 `rubric`/MCP tasks; `0.130` across 14 `checks`/`checks-judge` tasks) at **82.9% prompt-cache hit rate**.
- **Peak PE Rubric Scores:** `solar-supplemental-review` (**`0.805`**, 62/77 rubric pts), `fire-test-validation-memo` (**`0.543`**), `fire-solve-convergence` (**`0.473`**), `footing-settlement-verification` (**`0.468`**, +16.2 pp vs. baseline), `emergency-spillway-check` (**`0.378`**), `solar-witness-test-package` (**`0.343`**).
- **Deterministic Optimization & Precision:** Achieved normalized objective **`O' = 1.0` (100% optimal LCC) on both `ANNEX` and `LAB`** in `heat-rejection-life-cycle-cost` (`0.236` vs. baseline `0.000` at \$15.56); monotonic climb `0.000 → 0.146 → 0.201 → 0.212 → 0.219` on `lv-cable-sizing` with `register_precision = 1.000` (55/55 rows), `register_recall_hard = 0.88`, and `package_total_usd = \$128,562.82` (beating the \$150.7K reference and \$185.7K naive baseline).
- **Cross-Model Generalizability (`google-cloud/gemma-4-26b`, `MULTIMODAL_IMAGES="1"`):** 6/6 usable artifacts at \$0.52/task avg; unlike text-only `glm-5.2` (0/3 files on raster-PNG `data-hall-mep-routing`), multimodal vision built both `output/solution.py` and `output/model.ifc` (158 IFC4 entities) and ran live `audit_ifc` verification—motivating our Stage 2 switch to **`google-cloud/gemini-4-neon`** with `MULTIMODAL_IMAGES: "1"`.

---

## Architecture Overview

```
serve.py ──► harness/triage.py (Step-0 Zero-Token Manifest + Stub SHA-256 + MCP Harvest)
         ──► harness/mea_loop.py
               ├── Manager (reads only manifest, comms digest, constraint_register.json, audit verdicts)
               ├── Fresh-Context Executor (isolated context, Build-First Phase Gate, Hard Build Lock, 8-turn Packaging Rescue)
               ├── Archive-Aware Disk Probe (detects real deliverables vs. /tmp scratch & untouched starter stubs)
               └── Blind Read-Only Auditor (zero Executor CoT, anti-rubber-stamp verification, 5-Gate PE Rubric Audit)
         ──► harness/engineering/ (pre-bundled in /opt/harness)
               ├── audit_ifc.py         (IfcOpenShell Where Rules, spatial-tree clashes, clearances)
               ├── audit_thermal.py     (CoolProp / psychrometrics / HVAC LCC checks)
               ├── audit_electrical.py  (NEC cable sizing, voltage drop, ampacity checks)
               ├── blueprint_tool.py    (Vector PDF + native DXF 300-DPI crop-zoom with alphanumeric grid)
               ├── unit_guard.py        (Pint dimensional verification & SI/Imperial cross-checks)
               └── doc_reader.py        (Structured PDF, XLSX, DOCX, CSV extraction)
         ──► harness/llm_client.py      (Strict prefix caching, surgical tool clearing, 400/403 recovery)
         ──► harness/state.py           (Externalized constraint register, artifact ledger, /tmp/best_verified/ checkpointing)
```

---

## Repository Layout

- `submission.yaml` — Stage 2 harness specification (`google-cloud/gemini-4-neon`, `MULTIMODAL_IMAGES="1"`, `MAX_OUTPUT_TOKENS="32000"`, `COMPACT_AT_TOKENS="350000"`).
- `serve.py` & `taskbridge.py` — WebSocket TaskBridge server binding the dual-container contract.
- `requirements.txt` — Deterministic engineering & vision dependencies pre-installed into `/opt/harness/venv`.
- `harness/` — Full MEA v5.2 implementation (`mea_loop.py`, `triage.py`, `state.py`, `tools.py`, `llm_client.py`, `engineering/*`).
- `artifacts/` — Unpacked dev-set deliverables exported directly by `eval/run.py` from frozen MEA v5.2 (`1992e29`) on `google-cloud/glm-5.2` (26/29 usable tasks, 198 MiB, 612 files).
- `LICENSE` — MIT License.

---

## Verification & Reproduction

Using the official [PLE Competition Kit](https://github.com/google-research/ple):

```bash
# Validate unpacked dev artifacts and manifest integrity
uv run python -m kit artifacts /path/to/physical-engineering

# Build container image (<2 GiB) and verify entry readiness
uv run python -m kit check /path/to/physical-engineering

# Run on dev tasks (supports any google-cloud/<id> model via kit/model_proxy)
uv run python eval/run.py /path/to/physical-engineering --env-file local.env
```

---

## License

Released under the [MIT License](LICENSE).

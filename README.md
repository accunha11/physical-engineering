# Manage–Execute–Audit (MEA v8.0) Agent Harness for Physical-Engineering's Last Exam (PLE)

An open-source, verification-first multi-role agent harness built for Google's **Physical-Engineering's Last Exam (PLE)** competition. MEA v8.0 combines **cache-preserving persistent execution** (**88–93% prompt-cache hit rates**) with **smart image-history pruning** and toggleable **`CONSENSUS_BRANCHES` (`K=2`) constraint-union verification**, a **zero-token multi-format validator** (`.json`/`.csv`/`.xlsx`/`.py`/`.ifc`/`.dxf`/`.docx`/`.pdf`/`.zip`/placeholders), a **100% fresh Blind Read-Only PE Auditor** with **verbatim-citation constraint-register auditing (`register_audit.py`)**, **Step-0 rich corpus triage & MCP harvesting** (48 direct tools), and **11 pre-bundled industrial engineering & vision modules** (`/opt/harness`, 474 MiB compressed, <720 MB peak RSS under 4 GB RAM cap): 3D A\* IFC4 router with OpenCASCADE `base_ifc_path` obstacle auto-import + multi-storey + `IfcPropertySet` (`ifc_builder.py`), exact OpenCASCADE BRep clash/clearance QA (`audit_ifc.py`), OR-Tools global MILP / discrete assignment optimizer (`optimize_milp.py`), `pandapower` AC load flow & IEC 60909 short-circuit + SI/Imperial NEC electrical (`audit_electrical.py`), `anastruct` 2D FEA + `wntr` EPANET pipe networks + beam/diaphragm/geotech/Manning/hydraulics (`audit_structural.py`), `CoolProp` thermal (`audit_thermal.py`), `ezdxf` CAD QA (`audit_dxf.py`) & Matplotlib HQ CAD rendering + overlapping `auto_tiles` + `RapidOCR` (`blueprint_tool.py`), `Pint` unit guard (`unit_guard.py`), and unified document reader (`doc_reader.py`).

---

## Headline Empirical Results (`JUDGE_MODEL=glm-5.2-judge`)

### 1. Controlled 4-Way Ablation & Strict Pareto Dominance (5-Task Stratified Slice, `glm-5.2`)
| Harness Variant | Mean Score | Mean Cost / Task | Runtime | Score / \$ | Relative to Baseline |
|---|---:|---:|---:|---:|---|
| **Full MEA (Ours, R=4)** | **0.388** | **\$3.69** | **14,396 s** | **0.105** | **+8.3 pp (+27.2%), -30.0% cost, 1.82× score/\$** |
| **MEA v6.2 (R=3, 87.5% cache)** | **0.336** | **\$2.91** | **9,282 s** | **0.115** | **Beats baseline at -44.9% cost!** |
| MEA w/o Eng Tools, Blueprint & MCP | 0.327 | \$4.13 | 14,645 s | 0.079 | Dominated (-6.1 pp, +11.9% cost vs. Full MEA) |
| Official `custom-openai` Baseline | 0.305 | \$5.28 | 17,465 s | 0.058 | Strictly Pareto-dominated |
| MEA w/o Blind Auditor (R=1) | 0.247 | \$1.09 | 4,715 s | 0.227 | -14.1 pp; collapses to 0.000 on both `checks` tasks |

### 2. Full 29/29 Cross-Model Generalizability & MEA v6.2 Upgrades
Evaluated across **all 29 public dev tasks** on two distinct model families (**27/29 usable artifacts** exported into `artifacts/`):
- **`google-cloud/glm-5.2` (29/29 evaluated):** **`0.210` mean** (**24/29 non-zero**; Electrical `0.239`, Mechanical `0.231`, Civil `0.194`, Structural `0.146` — nearly tripled from `0.053` in v5.2 via `seismic-diaphragm-shear` `0.000 → 0.218` and `wind-diaphragm-shear` `0.000 → 0.152`). New all-time best on `lv-cable-sizing`: **`0.221` at \$3.79 and 91.8% cache** (-42% cheaper than v5.2). Peak rubric score: **`0.805`** (`solar-supplemental-review`, 62/77 PE pts); optimal **`O' = 1.0`** on both plants in `heat-rejection-life-cycle-cost`.
- **`google-cloud/gemma-4-26b` (`MULTIMODAL_IMAGES="1"`, 29/29 evaluated):** **`0.047` mean** (**15/29 non-zero**, including **13/14 `rubric`/MCP tasks**) at just **\$0.57/task** (7× cheaper); beat `glm-5.2` on `engineers-estimate-check` (`0.043` vs `0.000`) and built `output/solution.py` + 158-entity IFC4 on raster-PNG BIM tasks.

### 3. Monotonic Compute-Scaling Curve (`R = 1 → 2 → 3 → 4` MEA Rounds)
- `R=1`: `0.247` (\$1.09, 81.9% cache) → `R=2`: `0.260` (\$2.14, 89.7% cache) → `R=3`: **`0.336`** (\$2.91, 87.5% cache, `+0.099/\$` inflection) → `R=4`: **`0.388`** (\$3.69, `+0.067/\$` text-only plateau).

---

## Repository Layout

- `submission.yaml` — Stage 2 harness specification (`google-cloud/gemini-4-neon`, `MULTIMODAL_IMAGES="1"`, `MAX_OUTPUT_TOKENS="32000"`, `COMPACT_AT_TOKENS="350000"`, `HARD_MAX_TASK_USD="0"`).
- `serve.py` & `taskbridge.py` — WebSocket TaskBridge server binding the dual-container contract.
- `requirements.txt` — Pre-bundled industrial solver & vision stack (`ifcopenshell`, `ortools`, `pandapower`, `wntr`, `anastruct`, `CoolProp`, `tespy`, `ezdxf`, `matplotlib`, `pymupdf`, `rapidocr-onnxruntime`, `pint`, `openpyxl`, `python-docx`, `scipy`).
- `harness/` — Full MEA v8.0 implementation (`mea_loop.py`, `triage.py`, `state.py`, `tools.py`, `llm_client.py`, `engineering/{audit_ifc,ifc_builder,audit_dxf,audit_structural,optimize_milp,register_audit,blueprint_tool,doc_reader,audit_thermal,audit_electrical,unit_guard}.py`).
- `artifacts/` — Unpacked dev-set deliverables exported via `eval/run.py` on `google-cloud/glm-5.2` (**27/29 usable tasks**, 198 MiB, 615 files).
- `LICENSE` — MIT License.

---

## Verification & Reproduction

```bash
uv run python -m kit artifacts /path/to/physical-engineering
uv run python -m kit check /path/to/physical-engineering
uv run python eval/run.py /path/to/physical-engineering --env-file local.env
```

Released under the [MIT License](LICENSE).

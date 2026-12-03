"""Manage-Execute-Audit (MEA) orchestration loop for PLE.

Implements:
- Pillar 1: Manage-Execute-Audit loop with externalized verified state,
  fresh-context bounded execution, blind read-only auditor, and hard-gate
  blocking before sign-off.
- Pillar 4: Strict prefix immutability, surgical tool-result clearing, and
  per-call reasoning-effort tiering (`medium` extraction, `high` design/audit).
- Pillar 5: Step-0 MCP harvest + 5-gate Licensed-Engineer Rubric Audit.
- Pillar 6: Selective Best-of-N verified candidate synthesis on programmatic
  optimization tasks + `/tmp/best_verified/` checkpointed promotion + active
  `Session.time_left()` deadline watchdog.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import taskbridge

from harness.llm_client import (
    LLMClient,
    OutOfTime,
    parse_arguments,
    sanitize_utf8,
    surgical_clear_tool_results,
    visible,
)
from harness.state import ExternalState
from harness.tools import TOOL_SUBMIT_AUDIT, ToolRouter, make_tool
from harness.triage import TriageResult, run_step0_triage


def _env_bool(name: str, default: bool = True) -> bool:
  val = os.environ.get(name)
  if val is None:
    return default
  return val.strip().lower() not in ("0", "false", "no", "off", "")


def _env_int(name: str, default: int) -> int:
  try:
    return int(os.environ.get(name, str(default)))
  except ValueError:
    return default


def _env_float(name: str, default: float) -> float:
  try:
    return float(os.environ.get(name, str(default)))
  except ValueError:
    return default


TOOL_REGISTER_PLAN = make_tool(
    "register_plan",
    "Register all extracted engineering constraints, expected deliverables, "
    "and the first bounded Subtask Contract.",
    ["constraints", "deliverables", "first_subtask"],
    constraints={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Unique ID e.g. C001"},
                "category": {
                    "type": "string",
                    "enum": ["hard_constraint", "soft_constraint", "optimization_objective"],
                },
                "description": {"type": "string"},
                "source_citation": {"type": "string"},
                "deliverable_path": {"type": "string"},
                "verification_method": {"type": "string"},
            },
            "required": ["id", "category", "description"],
        },
    },
    deliverables={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Exact container file path"},
                "expected_format": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    first_subtask={
        "type": "object",
        "properties": {
            "goal": {"type": "string"},
            "subtask_type": {
                "type": "string",
                "enum": ["extraction", "design", "repair", "cost_optimization"],
            },
            "target_deliverables": {"type": "array", "items": {"type": "string"}},
            "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["goal", "subtask_type", "acceptance_criteria"],
    },
)

TOOL_DISPATCH_SUBTASK = make_tool(
    "dispatch_subtask",
    "Dispatch the next bounded Subtask Contract to a fresh-context Executor.",
    ["goal", "subtask_type", "acceptance_criteria"],
    goal={"type": "string"},
    subtask_type={
        "type": "string",
        "enum": ["extraction", "design", "repair", "cost_optimization"],
    },
    target_deliverables={"type": "array", "items": {"type": "string"}},
    acceptance_criteria={"type": "array", "items": {"type": "string"}},
    failure_focus={"type": "string", "description": "Exact failure coordinates/gaps to fix."},
)

MANAGER_SYSTEM = """You are the Principal Engineering Project Manager coordinating a physical-engineering task inside an isolated Linux container (no internet).
You do NOT write files directly. You maintain a rigorous Constraint Register and dispatch bounded Subtask Contracts to a fresh-context Executor, whose work is independently verified by a Blind Read-Only Auditor.

Rules:
1. Extract EVERY requirement from the task brief, project manifest, and MCP communications digest. Classify each as:
   - `hard_constraint`: safety/code limits, zero-clash clearances, unit requirements, exact deliverable paths/zip members/schemas, required MCP closeout actions. (Missing ANY hard constraint zeroes out the grade.)
   - `soft_constraint`: narrative justification, PE memo structure, conflict reconciliation, citations.
   - `optimization_objective`: minimizing installed cost, life-cycle cost, weight, etc.
2. List EVERY exact deliverable file path required by the task.
3. Keep Subtask Contracts focused, concrete, and verifiable. Never accept placeholder data, stub files, or "next steps" — every deliverable must contain complete, code-computed engineering results.
4. For `first_subtask`, prefer `subtask_type: "design"` so Round 1 extracts governing specs into `/tmp/ple_work_notes.md`, computes real engineering numbers via Python, writes ALL required deliverables (including any required `.zip` archive), and self-verifies them on disk before finishing.
5. Always use `register_plan` (on setup) or `dispatch_subtask` (on subsequent rounds) to emit structured contracts."""

EXECUTOR_SYSTEM = """You are a licensed-PE-grade physical-engineering Executor working in an isolated Linux container (no internet).
Your tools act inside the task container (`workdir`: {workdir}).{mcp_note}

Engineering Execution Discipline:
1. BUILD-FIRST, AUDIT-SECOND WORKFLOW (NEVER TIME OUT WITHOUT DELIVERABLES): Spend at most 15-20 turns extracting governing specs, schedules, drawings, and project rules into `/tmp/ple_work_notes.md`, THEN immediately write and run your modular Python builder script so a complete, non-empty, parseable set of ALL required deliverables exists on disk by mid-round! Do NOT spend 40+ turns reading every page of long reference standards before writing code — target the specific governing clauses/tables first, build a working solution, and use remaining turns + Repair Rounds to close any remaining gaps.
2. TIER-0 CONSTRAINT REGISTER COMPLETENESS: On ANY task requiring a `constraint_register` (`.csv` or `.xlsx`), omitting a constraint row forfeits grading credit EVEN IF the physical design passes it — systematically list every governing quantitative limit, code clause, siting/clearance/envelope rule, conflict resolution, and design-basis parameter from the project manifest with exact source citations!
3. DETERMINISTIC PARAMETRIC OPTIMIZATION & FAST PACKAGING: On sizing, equipment-selection, LCC, or routing optimization tasks, write a deterministic Python script that enumerates ALL feasible discrete vendor/catalog options, filters strictly by EVERY hard constraint (with margin), and selects the minimum-cost / maximum-NPV feasible optimum. Save solved numerical results to `/tmp/solved_results.json` FIRST so formatting/packaging scripts run in <1s without re-running long simulations!
4. ANTI-ANALYSIS-PARALYSIS ON RASTER DRAWINGS: Use `read_document` to inspect PDFs, DOCX, XLSX, DXF, and ZIP files cleanly. For raster blueprints (`.png`/`.jpg`), call `inspect_drawing(mode='index')` + `mode='zones'` ONCE per sheet and save all extracted coordinates/notes into `/tmp/ple_work_notes.md` within the first 15 turns — NEVER spend >15 turns writing ad-hoc numpy/PIL pixel-detector scripts in `/tmp/` without building and verifying an end-to-end deliverable first!
4. NEVER write placeholder values, dummy rows, stub sheets, or "TODO / Next Steps" into deliverables. Every number must be computed deterministically with Python (`bash` -> `python3`) or the bundled deterministic engineering tools (`read_document`, `audit_ifc`, `calc_thermal`, `calc_electrical`, `unit_check`, `inspect_drawing`).
5. ZERO-TOLERANCE RECONCILIATION & EXPLICIT DESIGN BASIS:
   - Check EVERY physical unit explicitly (SI and Imperial; watch for in vs ft factor-of-12, kW vs W, kips vs lbs, Pa vs psi, GPM vs CFS).
   - Ensure 100% numerical agreement across ALL deliverables (schedules, workbooks, CAD/IFC models, cost ledgers, and narrative summaries — recompute every total from raw schedule rows + unit price tables).
   - In every narrative deliverable (e.g., `design_basis.md`, memos, reports, constraint registers), explicitly state and cite EVERY governing code/standard, precedence order, boundary condition, assumption, exception, and numerical basis with exact source filename and section/page.
6. Produce real binary/office files (`.xlsx`, `.docx`, `.pdf`, `.dxf`, `.ifc`, `.zip`) via Python libraries. Whenever the task expects a `.zip` deliverable (e.g., `output/submission.zip`), build the `.zip` archive and inspect it with `read_document` to verify EVERY required member is present and non-empty.
7. For MCP workplace tasks (mail, chat, calendar, tracker), execute EVERY required closeout/reply/work-package action via `mcp_call` in addition to writing files.
8. Only stop without calling a tool once EVERY deliverable file (and `.zip` archive if required) exists on disk, is non-empty, and has been verified."""

AUDITOR_SYSTEM = """You are a Blind, Read-Only Independent Physical-Engineering Auditor (licensed PE reviewer).
You have ZERO write permissions and ZERO visibility into the Executor's internal reasoning. Trust NOTHING except physical files on disk and independent recomputation.

Your Mandatory Audit Protocol (be thorough AND efficient — consolidate checks into 1-2 comprehensive `verify_python` scripts so you finish well before the turn limit!):
1. Review the deterministic Disk Probe first, then physically inspect EVERY required deliverable path (and every member inside any `.zip` archive) using `read_document`, `read_file`, and `verify_python`. Do NOT call `read_file` on large binary input files — use `read_document` with specific `pages`, `sheet`, or `zip_member` arguments.
2. Check for disqualifying defects immediately:
   - Missing deliverable files, missing archive members, wrong filenames/paths, or unreadable/corrupt `.xlsx`/`.docx`/`.pdf`/`.ifc`/`.dxf`/`.zip`.
   - Placeholder text (`placeholder`, `TODO`, `TBD`, `N/A` where data is required, empty/header-only spreadsheets, zeroed-out schedules).
3. Independently audit the FOUR Universal Hard-Gate Failure Modes using `verify_python` and deterministic tools (`audit_ifc`, `calc_thermal`, `calc_electrical`, `unit_check`, `inspect_drawing`):
   a) **Unread-Document & Tier-0 Constraint Register Completeness Audit:** Check EVERY file in the Step-0 Project Manifest — did the deliverables AND any required `constraint_register` (`.csv`/`.xlsx`) capture EVERY hard & soft rule from EVERY spec, owner BOD, memo, letter, drawing note, vendor sheet, and procurement book? Missing a constraint row forfeits passing design credit — FAIL `overall_pass` if ANY governing project constraint or source document is missing or inaccurate in the register!
   b) **Package-Level / Global Constraints:** Explicitly verify every cross-item/system-wide rule (standardization limits, distinct-size caps, shared duct-bank/tray/manifold limits, total equipment/port coverage). ONE failed package-level constraint fails ALL items!
   c) **Zero-Tolerance Cross-File Reconciliation (ANTI-RUBBER-STAMP RULE):** NEVER copy `objective_cost`, totals, or compliance claims from the Executor's workbook/report. ALWAYS recompute costs, loads, capacities, margins, and row-by-row matches directly from the raw deliverable schedule + raw project price-book/spec tables inside `verify_python` (cross-checking SI & Imperial units). FAIL `overall_pass` if ANY recomputed total disagrees by >0.5% or ANY row/constraint fails!
   d) **Narrative / Design-Basis Completeness:** Verify that every governing code, precedence rule, boundary condition, assumption, exception, and basis value required by the brief is explicitly stated and cited in the narrative deliverable(s).
4. For IFC/BIM models: run `audit_ifc` and fail ANY hard clash, clearance violation, schema error, or unserved row/port.
5. For cost-minimization / sizing tasks: extract and report the exact verified numeric `objective_cost` so the Manager can compare candidates.
{pe_rubric_section}
6. You MUST conclude by calling `submit_audit_report` with exact, evidence-backed verdicts for every constraint ID and every registered deliverable path (do NOT add input `project/` files to `artifact_checks`), plus exact `failure_coordinates` for any failure."""

PE_RUBRIC_GATES_TEXT = """
5-Gate Licensed-Engineer Rubric Audit (MANDATORY for narrative/review/hybrid deliverables):
Check every narrative deliverable (memos, dispositions, specs, responses, work packages) against all 5 gates and record booleans in `pe_rubric_gates`:
- `gate1_upfront_disposition`: Explicit, unambiguous disposition up front (Go/No-Go, Approve/Revise, Compliant/Non-Compliant) directly answering the brief.
- `gate2_chronological_reconciliation`: Explicit chronological reconciliation of any conflict between older drawings/reports and newer MCP emails, addenda, or markups.
- `gate3_grounded_citations`: Exact code, standard, and specification clause citations grounded strictly in the project corpus.
- `gate4_calc_traces`: Transparent calculation traces displaying formula, inputs with explicit units, allowable limit, calculated value, and utilization/safety ratio.
- `gate5_complete_closeout`: Complete artifact verification confirming every requested file, sheet index update, comment disposition table, and MCP tracker/work-package closeout action was executed.
"""

PLACEHOLDER_STOP_RE = re.compile(
    r"\b(?:next steps|placeholder|ready for iterative refinement|to be completed|todo|not yet created|still need to)\b",
    re.I,
)


def _extract_json_fallback(text: str) -> dict[str, Any] | None:
  """Extracts a JSON object from model text if tool-calling was skipped."""
  text = visible(text)
  m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text)
  raw = m.group(1) if m else text[text.find("{") : text.rfind("}") + 1]
  if not raw:
    return None
  try:
    obj = json.loads(raw)
    return obj if isinstance(obj, dict) else None
  except ValueError:
    return None


def _watchdog_thresholds(total_sec: float | None) -> tuple[float, float, float]:
  """Returns `(soft_stop_sec, finalize_sec, hard_done_sec)` scaled to task budget."""
  if total_sec is None:
    return 1200.0, 600.0, 180.0
  if total_sec >= 3600:
    return 1200.0, 600.0, 180.0  # T-20m, T-10m, T-3m for 6-hour PLE tasks
  return (
      max(45.0, total_sec * 0.25),
      max(25.0, total_sec * 0.12),
      max(12.0, total_sec * 0.05),
  )


def _is_trivial_task(session: taskbridge.Session, triage: TriageResult) -> bool:
  """Detects tiny smoke/MCP connectivity tasks without hardcoding any task IDs."""
  n_files = int(triage.manifest_json.get("total_files") or 0)
  return len(session.instruction) < 450 and n_files <= 3


async def _probe_deliverables_on_disk(
    session: taskbridge.Session, state: ExternalState
) -> tuple[str, dict[str, Any], bool]:
  """Zero-token deterministic disk check of every registered deliverable path (incl. starter-stub detection)."""
  paths = list(state.artifacts.keys())
  init_hashes = state.initial_output_hashes
  probe_code = f"""
import hashlib, json, os, pathlib, re, zipfile
paths = {json.dumps(paths)}
init_hashes = {json.dumps(init_hashes)}
out = []
ph_re = re.compile(r"\\b(?:placeholder|TODO|TBD|insert here|dummy)\\b", re.I)
stub_re = re.compile(r"stub was never replaced|no model was authored|raise NotImplementedError", re.I)
for p in paths:
    pp = pathlib.Path(p)
    item = {{"path": p, "exists": pp.exists() and pp.is_file(), "size": 0, "is_stub": False}}
    if item["exists"]:
        sz = pp.stat().st_size
        item["size"] = sz
        if sz < 1_000_000 and p in init_hashes:
            try:
                if hashlib.sha256(pp.read_bytes()).hexdigest() == init_hashes[p]:
                    item["is_stub"] = True
            except Exception:
                pass
        ext = pp.suffix.lower()
        if ext == ".zip":
            try:
                with zipfile.ZipFile(pp) as zf:
                    item["zip_members"] = [{{"name": i.filename, "size": i.file_size}} for i in zf.infolist() if not i.is_dir()]
            except Exception as e:
                item["zip_error"] = str(e)
        elif ext in (".md", ".txt", ".csv", ".json", ".py", ".yaml", ".yml"):
            txt = pp.read_text(encoding="utf-8", errors="replace")[:40000]
            if sz < 4096 and stub_re.search(txt):
                item["is_stub"] = True
            hits = ph_re.findall(txt)
            if hits:
                item["placeholder_hits"] = len(hits)
    out.append(item)
work_notes = pathlib.Path("/tmp/ple_work_notes.md")
notes_text = ""
if work_notes.exists():
    notes_text = work_notes.read_text(encoding="utf-8", errors="replace")[:18000]
scripts = sorted(str(p) for p in pathlib.Path("/tmp").glob("*.py"))[:15]
print(json.dumps({{
    "deliverables": out,
    "work_notes_exists": work_notes.exists(),
    "work_notes_bytes": work_notes.stat().st_size if work_notes.exists() else 0,
    "work_notes_text": notes_text,
    "tmp_scripts": scripts,
}}))
""".strip()
  try:
    res = await session.exec(f"python3 - <<'PLE_PROBE_EOF'\n{probe_code}\nPLE_PROBE_EOF", timeout_sec=30)
    raw = sanitize_utf8(res.get("output") or "").strip()
    start = raw.find("{")
    data = json.loads(raw[start:]) if start >= 0 else {}
  except Exception as exc:
    return f"Disk probe error: {exc}", {}, False

  lines = ["### Deterministic Deliverable Disk Probe (Ground Truth)"]
  any_exists = False
  # Index members inside any existing zip archives so archive-only deliverables
  # are recognized as PRESENT INSIDE <zip> rather than falsely flagged MISSING.
  zip_member_index: dict[str, tuple[str, int]] = {}
  for item in data.get("deliverables") or []:
    if "zip_members" in item:
      zpath = item["path"]
      for m in item["zip_members"]:
        mname = str(m.get("name") or "")
        msize = int(m.get("size") or 0)
        zip_member_index[mname] = (zpath, msize)
        zip_member_index[os.path.basename(mname)] = (zpath, msize)

  for item in data.get("deliverables") or []:
    p = item["path"]
    exists = bool(item.get("exists"))
    size = int(item.get("size") or 0)
    is_stub = bool(item.get("is_stub"))
    in_zip_info = None
    if not exists:
      member_candidate = p.split("::")[-1].strip() if "::" in p else p
      bname = os.path.basename(member_candidate)
      if member_candidate in zip_member_index:
        in_zip_info = zip_member_index[member_candidate]
      elif bname in zip_member_index:
        in_zip_info = zip_member_index[bname]
      if in_zip_info and in_zip_info[1] > 0:
        exists = True
        size = in_zip_info[1]
    if exists and size > 0 and not is_stub:
      any_exists = True
    if p in state.artifacts:
      state.artifacts[p].exists = exists and not is_stub
      state.artifacts[p].size_bytes = size
    if is_stub:
      status_str = f"UNCHANGED STARTER STUB ({size:,} bytes — MUST BE REPLACED!)"
    elif in_zip_info:
      status_str = f"PRESENT INSIDE {in_zip_info[0]} ({size:,} bytes)"
    else:
      status_str = f"EXISTS ({size:,} bytes)" if exists else "MISSING"
    extra = ""
    if "zip_members" in item:
      members = ", ".join(f"{m['name']} ({m['size']:,}B)" for m in item["zip_members"][:15])
      extra = f" | zip_members=[{members}]"
    if "zip_error" in item:
      extra += f" | ZIP_CORRUPT={item['zip_error']}"
    if item.get("placeholder_hits"):
      extra += f" | WARNING: {item['placeholder_hits']} placeholder/TODO hit(s)"
    lines.append(f"- `{p}`: {status_str}{extra}")
  if data.get("tmp_scripts"):
    lines.append("- Existing builder scripts in `/tmp`: " + ", ".join(data["tmp_scripts"]))
  if data.get("work_notes_exists"):
    lines.append(f"- `/tmp/ple_work_notes.md`: EXISTS ({data.get('work_notes_bytes', 0):,} bytes)")
  state.save()
  return "\n".join(lines), data, any_exists


def _dedupe_and_cap_calls(
    calls: list[dict[str, Any]], max_calls: int = 8
) -> tuple[list[tuple[dict[str, Any], dict[str, Any] | str, str | None]], int]:
  """Deduplicates identical tool calls in one turn and caps parallel calls at 8."""
  seen: set[tuple[str, str]] = set()
  plan: list[tuple[dict[str, Any], dict[str, Any] | str, str | None]] = []
  skipped = 0
  executed = 0
  for call in calls:
    args = parse_arguments(call)
    sig = (call["name"], call["arguments"])
    if sig in seen:
      plan.append((call, args, "skipped: duplicate identical tool call in the same turn"))
      skipped += 1
    elif executed >= max_calls:
      plan.append((call, args, f"skipped: max {max_calls} tool calls per turn exceeded; issue remaining calls on next turn"))
      skipped += 1
    else:
      seen.add(sig)
      executed += 1
      plan.append((call, args, None))
  return plan, skipped


async def _run_manager_plan(
    session: taskbridge.Session,
    llm: LLMClient,
    state: ExternalState,
    triage: TriageResult,
    reserve_sec: float,
) -> dict[str, Any]:
  """Runs Step 1: Manager extracts constraints, deliverables, and first subtask."""
  user_content = (
      f"## Task Instruction\n{session.instruction}\n\n"
      f"## Step-0 Project Manifest\n{triage.manifest_text}\n\n"
      f"## Step-0 Task Regime Classification\n{triage.regime}: {triage.regime_rationale}\n"
  )
  if triage.mcp_digest_text:
    user_content += f"\n## Step-0 MCP Communications Digest\n{triage.mcp_digest_text}\n"
  user_content += (
      "\nCall `register_plan` now to register every constraint, every required "
      "deliverable path, and the first bounded Subtask Contract."
  )

  messages = [
      {"role": "system", "content": MANAGER_SYSTEM},
      {"role": "user", "content": user_content},
  ]
  for attempt in range(2):
    reply = await llm.complete(
        messages,
        tools=[TOOL_REGISTER_PLAN],
        tool_choice="auto",
        effort="medium",
        reserve_sec=reserve_sec,
        max_output=8192,
    )
    for call in reply.calls.values():
      if call["name"] == "register_plan":
        args = parse_arguments(call)
        if isinstance(args, dict):
          state.register_constraints(args.get("constraints") or [])
          state.register_artifacts(args.get("deliverables") or [])
          return args.get("first_subtask") or {
              "goal": "Execute all requirements in the task instruction cleanly.",
              "subtask_type": "design",
              "acceptance_criteria": ["All required deliverables created and verified."],
          }
    # Fallback if model answered with JSON or plain text instead of tool call
    parsed = _extract_json_fallback(reply.text)
    if parsed and ("constraints" in parsed or "first_subtask" in parsed):
      state.register_constraints(parsed.get("constraints") or [])
      state.register_artifacts(parsed.get("deliverables") or [])
      return parsed.get("first_subtask") or {
          "goal": "Execute all task deliverables completely.",
          "subtask_type": "design",
          "acceptance_criteria": ["All deliverables exist and pass verification."],
      }
    if attempt == 0:
      messages.append(reply.to_message())
      messages.append({
          "role": "user",
          "content": "Please call the `register_plan` tool with structured constraints, deliverables, and first_subtask.",
      })

  # Safe default if model still refused tool call
  state.register_constraints([{
      "id": "C001",
      "category": "hard_constraint",
      "description": "Satisfy every explicit requirement and deliverable path in the task instruction.",
  }])
  return {
      "goal": "Inspect all project files and produce all required deliverables completely with zero placeholders.",
      "subtask_type": "design",
      "acceptance_criteria": ["All required files written, non-empty, and numerically verified."],
  }


async def _run_manager_next_subtask(
    session: taskbridge.Session,
    llm: LLMClient,
    state: ExternalState,
    triage: TriageResult,
    mode: str,  # "repair" | "cost_optimization"
    reserve_sec: float,
) -> dict[str, Any]:
  """Manager inspects ONLY compact external state and dispatches next subtask."""
  if mode == "cost_optimization":
    directive = (
        "All hard constraints are currently AUDITED_PASS and safely checkpointed! "
        f"Current verified objective cost: {state.best_objective_cost}. "
        "Dispatch a bounded `cost_optimization` Subtask Contract instructing a "
        "fresh-context Executor to explore an alternative compliant topology, "
        "equipment selection, or discrete sizing optimization that strictly "
        "reduces cost while maintaining 100% hard-constraint compliance."
    )
  else:
    directive = (
        "Hard-Gate Block active: one or more hard constraints or deliverables "
        "failed or remain pending. Dispatch a targeted `repair` Subtask Contract "
        "carrying the Auditor's exact failure coordinates and critical gaps."
    )

  messages = [
      {"role": "system", "content": MANAGER_SYSTEM},
      {
          "role": "user",
          "content": (
              f"## Task Instruction\n{session.instruction}\n\n"
              f"## External Verified State\n{state.compact_summary()}\n\n"
              f"## Directive\n{directive}\n"
              "Call `dispatch_subtask` now."
          ),
      },
  ]
  reply = await llm.complete(
      messages,
      tools=[TOOL_DISPATCH_SUBTASK],
      tool_choice="auto",
      effort="medium",
      reserve_sec=reserve_sec,
      max_output=4096,
  )
  for call in reply.calls.values():
    if call["name"] == "dispatch_subtask":
      args = parse_arguments(call)
      if isinstance(args, dict):
        return args

  # Deterministic fallback contract using Auditor's exact failure coordinates
  unmet = state.unmet_hard_constraints()
  gaps = state.audit_history[-1].get("critical_gaps", []) if state.audit_history else []
  return {
      "goal": (
          f"Optimize verified design to lower cost below {state.best_objective_cost} while keeping all hard constraints satisfied."
          if mode == "cost_optimization"
          else "Fix every failed/pending hard constraint and deliverable gap reported by the Blind Auditor."
      ),
      "subtask_type": mode,
      "target_deliverables": list(state.artifacts.keys()),
      "acceptance_criteria": [f"{c.id}: {c.description}" for c in unmet[:10]] or ["All hard gates pass."],
      "failure_focus": "\n".join(str(g) for g in gaps[:10]),
  }


async def _run_fresh_executor(
    session: taskbridge.Session,
    llm: LLMClient,
    router: ToolRouter,
    state: ExternalState,
    triage: TriageResult,
    subtask: dict[str, Any],
    disk_probe: str,
    probe_data: dict[str, Any],
    round_num: int,
    *,
    max_turns: int,
    reserve_sec: float,
) -> str:
  """Runs a Fresh-Context Bounded Executor; raw trajectory is discarded afterward."""
  subtask_type = str(subtask.get("subtask_type") or "design")
  # Pillar 4: per-call reasoning-effort tiering (medium for extraction, high for design/repair/opt)
  effort = "medium" if subtask_type == "extraction" else "high"

  # Immutable prefix: [0] static system prompt, [1] task brief + Step-0 Manifest + MCP Digest
  prefix_user = (
      f"## Task Instruction\n{session.instruction}\n\n"
      f"## Step-0 Project Manifest\n{triage.manifest_text}\n"
  )
  if triage.mcp_digest_text:
    prefix_user += f"\n## Step-0 MCP Communications Digest\n{triage.mcp_digest_text}\n"

  # Deterministically inject ALL unmet constraints, missing deliverables, and Auditor failure coordinates
  # so a terse Manager goal (e.g. "repair") NEVER loses context across fresh rounds!
  unmet = state.unmet_hard_constraints()
  last_gaps = state.audit_history[-1].get("critical_gaps", []) if state.audit_history else []
  contract_lines = [
      f"## Bounded Subtask Contract (Round {round_num} | Type: {subtask_type})",
      f"**Goal:** {subtask.get('goal', '')}",
      "",
      disk_probe,
  ]
  if state.artifacts:
    contract_lines.append("\n**All Required Deliverables:** " + ", ".join(state.artifacts.keys()))
  if unmet:
    contract_lines.append("\n**Unmet Hard Constraints (MUST ALL PASS):**")
    for c in unmet:
      coord = f" [FAIL_AT: {c.failure_coordinates}]" if c.failure_coordinates else ""
      ev = f" — last audit: {c.last_audit_evidence[:180]}" if c.last_audit_evidence else ""
      contract_lines.append(f"- {c.id}: {c.description}{coord}{ev}")
  if subtask.get("acceptance_criteria"):
    contract_lines.append("\n**Acceptance Criteria:**")
    for ac in subtask["acceptance_criteria"]:
      contract_lines.append(f"- {ac}")
  if subtask.get("failure_focus") or last_gaps:
    contract_lines.append("\n**Auditor Failure Coordinates / Critical Gaps to Fix:**")
    if subtask.get("failure_focus"):
      contract_lines.append(str(subtask["failure_focus"]))
    for g in last_gaps[:12]:
      contract_lines.append(f"- {g}")
  notes_text = str(probe_data.get("work_notes_text") or "").strip()
  if notes_text:
    contract_lines.append(
        "\n## Extracted Engineering Work Notes Already Saved in `/tmp/ple_work_notes.md`\n"
        "Use these verified notes directly — DO NOT waste turns re-reading files that are already extracted below!\n\n"
        + notes_text[:16000]
    )
  contract_lines.append(
      "\nExecute this contract completely with zero placeholders. Write modular Python "
      "builder scripts under `/tmp/` (use `write_file` with `append=true` if a script "
      "is large — never emit giant single-call JSON blobs), execute them to produce "
      "EVERY required deliverable AND any required `.zip` archive on disk, and verify "
      "them via `read_document` before finishing."
  )

  messages: list[dict[str, Any]] = [
      {
          "role": "system",
          "content": EXECUTOR_SYSTEM.format(
              workdir=session.workdir,
              mcp_note=router.mcp_prompt_note(),
          ),
      },
      {"role": "user", "content": prefix_user},
      {"role": "user", "content": "\n".join(contract_lines)},
  ]
  tools = router.executor_tools()
  build_only_tools = [
      t for t in tools
      if (t.get("function") or {}).get("name") not in ("read_document", "inspect_drawing")
  ]
  nudges = 0
  last_summary = ""
  wrote_deliverable = False
  build_lock_active = False
  mid_turn = max(6, int(max_turns * 0.40))
  lock_turn = max(mid_turn + 4, max_turns - 18)

  for turn in range(max_turns):
    left = session.time_left()
    if left is not None and left <= reserve_sec:
      await session.log(f"executor r{round_num}: stopping for reserve ({left:.0f}s left)")
      break

    # Real-deliverable Build-First Phase Gate:
    # - At 40% turns: live disk check + checkpoint nudge if zero real deliverables exist.
    # - At final 18 turns (`lock_turn`): HARD BUILD LOCK strips `read_document` &
    #   `inspect_drawing` until real deliverables exist on disk, preventing ERR_NO_SUBMISSION!
    if max_turns >= 12 and not wrote_deliverable and turn in (mid_turn, lock_turn):
      live_probe, _, has_real = await _probe_deliverables_on_disk(session, state)
      if has_real:
        wrote_deliverable = True
        build_lock_active = False
      elif turn == mid_turn:
        messages.append({
            "role": "user",
            "content": (
                f"MID-SUBTASK BUILD CHECKPOINT (turn {turn}/{max_turns}): ZERO real deliverables "
                "exist on disk yet!\n"
                f"{live_probe}\n\n"
                "Save your verified facts to `/tmp/ple_work_notes.md`, then write and run your "
                "modular Python builder script NOW to create EVERY required deliverable on disk."
            ),
        })
      else:
        build_lock_active = True
        await session.log(f"exec r{round_num} t{turn+1}: HARD BUILD LOCK engaged (0 deliverables on disk)")
        messages.append({
            "role": "user",
            "content": (
                f"HARD BUILD LOCK ACTIVE (turn {turn}/{max_turns}, ZERO real deliverables on disk): "
                "`read_document` and `inspect_drawing` are DISABLED until you build the required deliverables!\n"
                f"{live_probe}\n\n"
                "STOP reading reference files and STOP exploratory `/tmp/` scripts IMMEDIATELY. "
                "Write `/tmp/ple_work_notes.md` and write + run your Python builder script RIGHT NOW "
                "to create EVERY required output file (and any `.zip` archive) on disk!"
            ),
        })

    if build_lock_active and not wrote_deliverable and turn > lock_turn and turn % 4 == 0:
      _, _, has_real = await _probe_deliverables_on_disk(session, state)
      if has_real:
        wrote_deliverable = True
        build_lock_active = False

    active_tools = build_only_tools if (build_lock_active and not wrote_deliverable) else tools
    try:
      reply = await llm.complete(
          messages,
          tools=active_tools,
          tool_choice="auto",
          effort=effort,
          reserve_sec=reserve_sec,
      )
    except OutOfTime:
      break

    # Guard against truncated tool calls when hitting max_output: NEVER append
    # a broken/truncated tool_call turn to history (prevents Vertex/GLM 400s!).
    if reply.calls and reply.finish == "length":
      bad_trunc = any(isinstance(parse_arguments(dict(c)), str) for c in reply.calls.values())
      if bad_trunc:
        await session.log(f"exec r{round_num} t{turn+1}: discarded truncated tool call (finish=length); nudging modular write")
        messages.append({
            "role": "user",
            "content": (
                "Your previous tool call was cut off at the output token limit. "
                "Write smaller modular scripts (or use `write_file` with `append=true` in <=200-line chunks) and continue."
            ),
        })
        continue

    if reply.text or reply.calls:
      messages.append(reply.to_message())
    text = visible(reply.text)
    if text:
      last_summary = text

    if not reply.calls:
      # Guard against premature baseline-style stops ("placeholder" / "Next Steps")
      if (
          nudges < 2
          and turn < max_turns - 2
          and (not text or PLACEHOLDER_STOP_RE.search(text))
      ):
        nudges += 1
        messages.append({
            "role": "user",
            "content": (
                "Do NOT stop with placeholders or 'Next Steps'. Complete every "
                "required file, calculation, and archive member on disk right now, "
                "verify them with python3, and only then summarize."
            ),
        })
        continue
      break

    nudges = 0
    call_plan, _ = _dedupe_and_cap_calls(list(reply.calls.values()), max_calls=8)
    for call, args, skip_reason in call_plan:
      if skip_reason:
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": skip_reason,
        })
        continue
      await session.log(
          f"exec r{round_num} t{turn+1}: {call['name']} {call['arguments'][:160]}"
      )
      if call["name"] in ("write_file", "edit_file") and isinstance(args, dict):
        target_p = str(args.get("path") or "")
        if target_p and not target_p.startswith("/tmp/"):
          wrote_deliverable = True
      if isinstance(args, dict):
        result_text, img_blocks = await router.execute(
            call["name"], args, read_only=False
        )
      else:
        result_text, img_blocks = args, None

      messages.append({
          "role": "tool",
          "tool_call_id": call["id"],
          "content": sanitize_utf8(result_text),
      })
      if img_blocks:
        # Attach multimodal crop cleanly in a follow-up user turn (portable across OpenAI/Gemini/Claude)
        messages.append({"role": "user", "content": img_blocks})

    # Append dynamic time update strictly to newest turn (prefix stays immutable!)
    left = session.time_left()
    if left is not None and messages[-1].get("role") == "tool":
      messages[-1]["content"] += f"\n[round {round_num} | turn {turn+1}/{max_turns} | {int(left // 60)}m left]"

    # Surgical tool-result clearing every 8 turns to keep prompt lean & cache-friendly
    if (turn + 1) % 8 == 0:
      surgical_clear_tool_results(messages, keep_recent_tools=6, min_chars=2000)

  return last_summary


async def _run_blind_auditor(
    session: taskbridge.Session,
    llm: LLMClient,
    router: ToolRouter,
    state: ExternalState,
    triage: TriageResult,
    disk_probe: str,
    round_num: int,
    *,
    enable_pe_audit: bool,
    max_turns: int,
    reserve_sec: float,
) -> dict[str, Any]:
  """Runs the Blind Read-Only Independent Auditor (zero Executor visibility)."""
  pe_section = (
      PE_RUBRIC_GATES_TEXT
      if enable_pe_audit and state.regime in ("rubric-deliverable", "hybrid")
      else ""
  )
  audit_prompt = (
      f"## Task Instruction\n{session.instruction}\n\n"
      f"## Step-0 Project Manifest\n{triage.manifest_text}\n"
  )
  if triage.mcp_digest_text:
    audit_prompt += f"\n## Step-0 MCP Communications Digest\n{triage.mcp_digest_text}\n"
  audit_prompt += (
      f"\n{disk_probe}\n\n"
      f"## Constraints & Registered Deliverables to Audit (Round {round_num})\n"
      f"{state.compact_summary()}\n\n"
      "Inspect ONLY the actual deliverables on disk (and read-only MCP state). "
      "Use `read_document` (NOT raw `read_file`) on PDF/DOCX/XLSX/DXF/ZIP files. "
      "Run independent verification scripts (`verify_python`) and deterministic tools "
      "(`audit_ifc`, `calc_thermal`, `calc_electrical`, `unit_check`, `inspect_drawing`) "
      "as applicable. Then call `submit_audit_report`."
  )

  messages: list[dict[str, Any]] = [
      {"role": "system", "content": AUDITOR_SYSTEM.format(pe_rubric_section=pe_section)},
      {"role": "user", "content": audit_prompt},
  ]
  tools = router.auditor_tools()
  submitted_report: dict[str, Any] | None = None

  for turn in range(max_turns):
    left = session.time_left()
    if left is not None and left <= reserve_sec:
      break
    turns_left = max_turns - turn
    force_submit = turns_left <= 2
    if turns_left == 4 and max_turns >= 8:
      messages.append({
          "role": "user",
          "content": (
              "AUDIT DEADLINE WARNING (4 turns left): Consolidate any remaining "
              "recomputation/reconciliation checks into ONE `verify_python` call now, "
              "then call `submit_audit_report` with every verified defect and exact failure coordinates."
          ),
      })
    elif force_submit:
      messages.append({
          "role": "user",
          "content": (
              f"AUDIT FINAL CALL ({turns_left} turn(s) left): STOP running reads/scripts. "
              "Call `submit_audit_report` RIGHT NOW with your structured verdict, objective_cost, "
              "constraint_verdicts, artifact_checks, and critical_gaps."
          ),
      })
    active_tools = [TOOL_SUBMIT_AUDIT] if force_submit else tools
    try:
      reply = await llm.complete(
          messages,
          tools=active_tools,
          tool_choice="auto",
          effort="high",
          reserve_sec=reserve_sec,
      )
    except OutOfTime:
      break

    # Guard against truncated tool calls when hitting max_output: NEVER append
    # a broken/truncated tool_call turn to history (prevents Vertex/GLM 400s!).
    if reply.calls and reply.finish == "length":
      bad_trunc = any(isinstance(parse_arguments(dict(c)), str) for c in reply.calls.values())
      if bad_trunc:
        await session.log(f"audit r{round_num} t{turn+1}: discarded truncated tool call (finish=length); nudging concise audit call")
        messages.append({
            "role": "user",
            "content": (
                "Your previous tool call was cut off at the output token limit. "
                "Keep your `verify_python` script or `submit_audit_report` evidence strings concise (<=200 chars per constraint) and retry."
            ),
        })
        continue

    if reply.text or reply.calls:
      messages.append(reply.to_message())

    if not reply.calls:
      parsed = _extract_json_fallback(reply.text)
      if parsed and "overall_pass" in parsed:
        submitted_report = parsed
        break
      if turn < max_turns - 1:
        messages.append({
            "role": "user",
            "content": "You must call `submit_audit_report` with your structured verdict.",
        })
        continue
      break

    call_plan, _ = _dedupe_and_cap_calls(list(reply.calls.values()), max_calls=8)
    for call, args, skip_reason in call_plan:
      if skip_reason:
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": skip_reason,
        })
        continue
      await session.log(
          f"audit r{round_num} t{turn+1}: {call['name']} {call['arguments'][:160]}"
      )
      if call["name"] == "submit_audit_report" and isinstance(args, dict):
        if (
            "overall_pass" not in args
            or (not args.get("summary") and not args.get("constraint_verdicts"))
        ):
          messages.append({
              "role": "tool",
              "tool_call_id": call["id"],
              "content": (
                  "error: submit_audit_report was empty or missing required fields. "
                  "You MUST provide `overall_pass`, `constraint_verdicts`, `artifact_checks`, "
                  "`critical_gaps`, and `summary`."
              ),
          })
          continue
        submitted_report = args
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": "Audit report recorded.",
        })
        continue
      if isinstance(args, dict):
        result_text, img_blocks = await router.execute(
            call["name"], args, read_only=True
        )
      else:
        result_text, img_blocks = args, None
      messages.append({
          "role": "tool",
          "tool_call_id": call["id"],
          "content": sanitize_utf8(result_text),
      })
      if img_blocks:
        messages.append({"role": "user", "content": img_blocks})

    if submitted_report is not None:
      break

    # Keep Auditor prompt lean & cache-friendly during multi-turn verification
    if (turn + 1) % 6 == 0:
      surgical_clear_tool_results(messages, keep_recent_tools=5, min_chars=2000)

  if submitted_report is None:
    return {
        "overall_pass": False,
        "constraint_verdicts": [
            {
                "id": c.id,
                "status": "failed",
                "evidence": "Auditor did not complete structured verification before turn/time cap.",
            }
            for c in state.constraints.values()
            if c.status != "audited_pass"
        ],
        "artifact_checks": [],
        "critical_gaps": ["Independent audit did not finish; re-check deliverables."],
        "summary": "Audit incomplete.",
    }
  return submitted_report


def _build_final_message(
    state: ExternalState,
    last_executor_summary: str,
    usage_summary: str,
) -> str:
  """Composes a concise, PE-grade final message for rubric & hybrid graders."""
  parts: list[str] = []
  if state.best_final_summary:
    parts.append(state.best_final_summary.strip())
  elif last_executor_summary:
    parts.append(last_executor_summary.strip())

  if state.artifacts:
    parts.append("\n## Deliverables Verified")
    for a in state.artifacts.values():
      parts.append(f"- `{a.path}` ({a.audit_status}, {a.size_bytes:,} bytes)")

  if state.audit_history:
    last = state.audit_history[-1]
    parts.append(
        f"\n## Independent Audit Status (Round {last['round']})\n"
        f"- Overall pass: {last['overall_pass']} | Passed: {last['passed']} | Failed: {last['failed']}"
    )
    if state.best_objective_cost is not None:
      parts.append(f"- Verified objective cost: {state.best_objective_cost}")
    if last.get("summary"):
      parts.append(f"- Auditor summary: {last['summary']}")

  parts.append(f"\n<!-- harness_usage: {usage_summary} -->")
  return "\n".join(parts).strip() or "Completed task deliverables."


async def run_mea_harness(session: taskbridge.Session) -> str:
  """Main entry point for the verification-first MEA harness."""
  start_mono = time.monotonic()
  total_sec = session.time_left()
  soft_stop_sec, finalize_sec, hard_done_sec = _watchdog_thresholds(total_sec)

  enable_mcp_harvest = _env_bool("ENABLE_MCP_HARVEST", True)
  enable_eng_tools = _env_bool("ENABLE_ENG_TOOLS", True)
  enable_blueprint_tool = _env_bool("ENABLE_BLUEPRINT_TOOL", True)
  enable_cost_opt = _env_bool("ENABLE_COST_OPT", True)
  enable_pe_audit = _env_bool("ENABLE_PE_AUDIT", True)
  enable_best_of_n = _env_bool("ENABLE_BEST_OF_N", True)
  max_mea_rounds = _env_int("MAX_MEA_ROUNDS", 4)
  max_subtask_turns = _env_int("MAX_SUBTASK_TURNS", 75)
  max_audit_turns = _env_int("MAX_AUDIT_TURNS", 24)
  max_opt_candidates = _env_int("MAX_OPTIMIZE_CANDIDATES", 2)
  max_task_usd = _env_float("MAX_TASK_USD", 12.0)

  session_id = str(session.task.get("session") or "sess")
  state = ExternalState(session_id)
  llm = LLMClient(session)
  last_executor_summary = ""

  try:
    await session.log(
        f"mea: start model={llm.model} workdir={session.workdir} "
        f"mcp={len(session.mcp_servers)} budget={total_sec}s"
    )

    # Step 0: Deterministic Zero-Token Triage + Mandatory MCP Harvest + Regime
    triage = await run_step0_triage(
        session, state.root, enable_mcp_harvest=enable_mcp_harvest
    )
    state.regime = triage.regime
    state.regime_rationale = triage.regime_rationale
    state.initial_output_hashes = dict(triage.manifest_json.get("output_initial_hashes") or {})
    state.save()

    router = ToolRouter(
        session,
        state,
        triage.mcp_servers,
        enable_eng_tools=enable_eng_tools,
        enable_blueprint_tool=enable_blueprint_tool,
    )

    trivial = _is_trivial_task(session, triage)
    if trivial:
      max_mea_rounds = min(max_mea_rounds, 2)
      max_subtask_turns = min(max_subtask_turns, 10)
      max_audit_turns = min(max_audit_turns, 6)

    # Step 1: Manager extracts constraints & dispatches initial Subtask Contract
    subtask = await _run_manager_plan(
        session, llm, state, triage, reserve_sec=finalize_sec
    )
    await session.log(
        f"mea: registered {len(state.constraints)} constraints, "
        f"{len(state.artifacts)} deliverables; regime={state.regime}"
    )

    opt_attempts = 0
    for round_num in range(1, max_mea_rounds + 1):
      left = session.time_left()
      if left is not None and left <= soft_stop_sec:
        await session.log(f"mea: watchdog soft-stop ({left:.0f}s left <= {soft_stop_sec:.0f}s)")
        break

      subtask_type = str(subtask.get("subtask_type") or "design")
      state.subtask_history.append({
          "round": round_num,
          "type": subtask_type,
          "goal": str(subtask.get("goal") or "")[:300],
      })
      state.save()

      # 2a. Fresh-Context Bounded Executor (fed deterministic ground-truth disk probe + work notes)
      pre_probe, pre_data, _ = await _probe_deliverables_on_disk(session, state)
      round_turns = max_subtask_turns if round_num == 1 else max(40, max_subtask_turns - 15)
      exec_summary = await _run_fresh_executor(
          session,
          llm,
          router,
          state,
          triage,
          subtask,
          pre_probe,
          pre_data,
          round_num,
          max_turns=round_turns,
          reserve_sec=finalize_sec,
      )
      if exec_summary:
        last_executor_summary = exec_summary
        session.final_message = _build_final_message(
            state, last_executor_summary, llm.usage.summary()
        )

      # 2a-bis. Deterministic Packaging-Rescue Micro-Pass (max 6 turns):
      # If any registered deliverable is STILL missing after Executor finished while
      # /tmp/*.py builder scripts exist, run a tiny build-only rescue pass so we NEVER
      # lose an entire task to a 1-line KeyError right before writing submission.zip!
      post_probe, post_data, any_deliverable_exists = await _probe_deliverables_on_disk(session, state)
      missing_paths = [
          d["path"]
          for d in (post_data.get("deliverables") or [])
          if not d.get("exists") or d.get("is_stub")
      ]
      has_tmp_scripts = bool(post_data.get("tmp_scripts"))
      if (
          missing_paths
          and has_tmp_scripts
          and not trivial
          and (session.time_left() is None or session.time_left() > finalize_sec + 60)
          and (llm.hard_max_usd <= 0 or llm.usage.estimated_usd < llm.hard_max_usd - 0.15)
      ):
        await session.log(
            f"mea r{round_num}: packaging-rescue micro-pass ({len(missing_paths)} missing deliverables, "
            f"{len(post_data.get('tmp_scripts') or [])} /tmp scripts)"
        )
        rescue_contract = {
            "goal": (
                "PACKAGING RESCUE: Your Python builder scripts ALREADY exist in `/tmp/`, "
                f"but {len(missing_paths)} required deliverable(s) are still missing or unchanged stubs on disk: "
                + ", ".join(missing_paths[:10])
                + ". DO NOT re-read reference PDFs or re-run long explorations. Immediately inspect/fix any "
                "error in your `/tmp/` builder script and RUN it now so EVERY required deliverable and any "
                "`.zip` archive exists and is non-empty on disk!"
            ),
            "subtask_type": "repair",
            "target_deliverables": missing_paths,
            "acceptance_criteria": [f"Create and verify non-empty `{p}` on disk." for p in missing_paths[:10]],
        }
        rescue_summary = await _run_fresh_executor(
            session,
            llm,
            router,
            state,
            triage,
            rescue_contract,
            post_probe,
            post_data,
            round_num,
            max_turns=8,
            reserve_sec=finalize_sec,
        )
        if rescue_summary:
          last_executor_summary = rescue_summary
        post_probe, post_data, any_deliverable_exists = await _probe_deliverables_on_disk(session, state)

      # Check watchdog before Blind Audit
      left = session.time_left()
      if left is not None and left <= finalize_sec:
        await session.log(f"mea: watchdog finalize threshold ({left:.0f}s left)")
        break

      # 2b. Zero-Token Disk Probe + Blind Read-Only Independent Auditor
      if state.artifacts and not any_deliverable_exists and not trivial:
        # Zero-token short-circuit: do NOT burn 15 Auditor LLM calls to confirm an empty output/ dir!
        await session.log(f"mea r{round_num}: disk probe found 0 deliverable files -> skipping LLM audit, forcing immediate build")
        report = {
            "overall_pass": False,
            "constraint_verdicts": [
                {
                    "id": c.id,
                    "status": "failed",
                    "evidence": "Zero deliverables exist on disk yet.",
                    "failure_coordinates": "output/ directory empty",
                }
                for c in state.constraints.values()
                if c.category == "hard_constraint"
            ],
            "artifact_checks": [
                {"path": p, "exists": False, "status": "failed", "notes": "Missing on disk"}
                for p in state.artifacts
            ],
            "critical_gaps": [
                f"MISSING DELIVERABLE: {p} does not exist on disk yet. Stop reading and write+run your Python generator script to build all deliverables NOW."
                for p in state.artifacts
            ],
            "summary": "Deterministic Disk Probe found zero deliverables on disk; immediate build required.",
        }
      else:
        report = await _run_blind_auditor(
            session,
            llm,
            router,
            state,
            triage,
            post_probe,
            round_num,
            enable_pe_audit=enable_pe_audit and not trivial,
            max_turns=max_audit_turns,
            reserve_sec=hard_done_sec,
        )
      audit_entry = state.apply_audit_report(round_num, report)
      await session.log(
          f"mea r{round_num} audit: pass={audit_entry['overall_pass']} "
          f"hard_cleared={state.all_hard_gates_cleared()} "
          f"cost={audit_entry['objective_cost']} | {llm.usage.summary()}"
      )

      # 2c. Checkpointed Artifact Promotion / Rollback
      raw_cost = audit_entry.get("objective_cost")
      cand_cost = float(raw_cost) if isinstance(raw_cost, (int, float)) else None
      cleared = state.all_hard_gates_cleared() or (
          audit_entry["overall_pass"] and not state.unmet_hard_constraints()
      )

      if cleared:
        improved = (
            state.best_verified_round == 0
            or cand_cost is None
            or state.best_objective_cost is None
            or cand_cost < state.best_objective_cost
        )
        if improved:
          promoted = await state.promote_verified_checkpoints(
              session,
              round_num,
              objective_cost=cand_cost,
              final_summary=last_executor_summary,
          )
          await session.log(
              f"mea r{round_num}: promoted {len(promoted)} verified checkpoint(s) "
              f"(cost={cand_cost})"
          )
        elif state.checkpoint_manifest:
          restored = await state.restore_best_checkpoints(session)
          await session.log(
              f"mea r{round_num}: optimization cost {cand_cost} >= best "
              f"{state.best_objective_cost}; restored {len(restored)} checkpoint(s)"
          )
      elif subtask_type == "cost_optimization" and state.checkpoint_manifest:
        restored = await state.restore_best_checkpoints(session)
        await session.log(
            f"mea r{round_num}: optimization broke a hard gate; rolled back "
            f"{len(restored)} verified checkpoint(s)"
        )

      # 2d. Hard-Gate Blocking & Selective Best-of-N Optimization
      session.final_message = _build_final_message(
          state, last_executor_summary, llm.usage.summary()
      )

      if not cleared:
        if round_num == max_mea_rounds:
          break
        subtask = await _run_manager_next_subtask(
            session, llm, state, triage, mode="repair", reserve_sec=finalize_sec
        )
        continue

      # All hard gates cleared! Check Selective Best-of-N optimization eligibility.
      has_opt_obj = any(
          c.category == "optimization_objective" for c in state.constraints.values()
      )
      elapsed_min = (time.monotonic() - start_mono) / 60.0
      left = session.time_left()
      can_optimize = (
          not trivial
          and (enable_cost_opt or enable_best_of_n)
          and state.regime in ("programmatic-optimization", "hybrid")
          and has_opt_obj
          and opt_attempts < max_opt_candidates
          and round_num < max_mea_rounds
          and elapsed_min < 90.0
          and (left is None or left > soft_stop_sec + 600)
          and llm.usage.estimated_usd < max_task_usd
      )
      if can_optimize:
        opt_attempts += 1
        await session.log(
            f"mea: launching selective Best-of-N optimization candidate "
            f"{opt_attempts}/{max_opt_candidates} (best_cost={state.best_objective_cost})"
        )
        subtask = await _run_manager_next_subtask(
            session,
            llm,
            state,
            triage,
            mode="cost_optimization",
            reserve_sec=finalize_sec,
        )
        continue

      # Done cleanly with all hard gates verified!
      break

    # Step 3: Final Watchdog Checkpoint Restoration (never leave broken unverified edits)
    latest_passed = bool(state.audit_history and state.audit_history[-1].get("overall_pass"))
    if not latest_passed and state.checkpoint_manifest:
      restored = await state.restore_best_checkpoints(session)
      await session.log(
          f"mea finalize: restored {len(restored)} best-verified checkpoint(s) from round {state.best_verified_round}"
      )

    final_msg = _build_final_message(state, last_executor_summary, llm.usage.summary())
    session.final_message = final_msg
    await session.log(f"mea: finished | {llm.usage.summary()}")
    return final_msg
  finally:
    state.cleanup()

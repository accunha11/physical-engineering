"""Role-scoped tool definitions and execution router for the MEA harness.

Provides:
- Container tools: `bash`, `read_file`, `write_file`, `edit_file` (with strict
  role gating so the Blind Read-Only Auditor has zero write tools).
- Read-only Auditor verification tool: `verify_python` (runs an independent
  Python verification script in `/tmp` inside the task container while verifying
  registered deliverable file hashes did not change).
- MCP tools: `mcp_find` + `mcp_call` (plus direct exposure for tiny catalogs),
  with mutating MCP calls blocked for the Blind Read-Only Auditor.
- Local `/opt/harness` engineering tool bridges (Pillar 2 & 3): `audit_ifc`,
  `inspect_drawing`, `calc_thermal`, `calc_electrical`, `unit_check`.
- Protocol/resource guardrails: UTF-8 sanitization, ≤10 MB read_file guard,
  strict bash timeout clamping, and automatic `/tmp` scratch cleanup.
"""

from __future__ import annotations

import asyncio
import base64
import gc
import hashlib
import json
import os
import pathlib
import re
from typing import Any

import taskbridge

from harness.llm_client import clip, sanitize_utf8
from harness.state import ExternalState
from harness.triage import MUTATING_TOOL_RE, ManagedMCPServer

DIRECT_MCP_CHARS = 48_000
MAX_DIRECT_MCP_TOOLS = 48
MAX_IMAGE_BYTES = 1_500_000  # keep multimodal payloads compact & safe from HTTP 400


def make_tool(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
  """Creates an OpenAI-format function tool schema."""
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


def _unique_name(name: str, taken: Any) -> str:
  cand, n = name[:64], 1
  while cand in taken:
    n += 1
    cand = f"{name[:63 - len(str(n))]}_{n}"
  return cand


# Core container tools
TOOL_BASH = make_tool(
    "bash",
    "Run a bash command in the task container (fresh subshell in workdir). "
    "Use for python3 scripts, file inspection, calculations, and packaging.",
    ["command"],
    command={"type": "string"},
    timeout_sec={"type": "integer", "description": "Timeout in seconds (default 120, max 300)."},
)
TOOL_READ_FILE = make_tool(
    "read_file",
    "Read a text file from the task container (max 10 MB). Binary documents "
    "(.pdf, .docx, .xlsx, .zip, .dxf) are automatically parsed via /opt/harness.",
    ["path"],
    path={"type": "string"},
)
TOOL_READ_DOCUMENT = make_tool(
    "read_document",
    "Deterministically parse PDF, DOCX, XLSX, DXF, or ZIP files using "
    "/opt/harness libraries (PyMuPDF, openpyxl, python-docx, ezdxf, zipfile). "
    "Use `pages` (e.g. '1-5') for PDFs, `sheet` for XLSX, or `zip_member` to "
    "inspect a specific file inside a .zip archive.",
    ["path"],
    path={"type": "string", "description": "Container path to document/archive."},
    pages={"type": "string", "description": "Optional PDF page range e.g. '1-5,8'."},
    sheet={"type": "string", "description": "Optional XLSX worksheet name."},
    zip_member={"type": "string", "description": "Optional member path inside a .zip archive."},
)
TOOL_WRITE_FILE = make_tool(
    "write_file",
    "Create or overwrite a file in the task container; parent dirs are created.",
    ["path", "content"],
    path={"type": "string"},
    content={"type": "string"},
    append={"type": "boolean", "description": "Append to end of file instead of overwriting."},
)
TOOL_EDIT_FILE = make_tool(
    "edit_file",
    "Replace exact text in a file inside the task container.",
    ["path", "old_text", "new_text"],
    path={"type": "string"},
    old_text={"type": "string"},
    new_text={"type": "string"},
    replace_all={"type": "boolean"},
)
TOOL_VERIFY_PYTHON = make_tool(
    "verify_python",
    "Run an independent read-only Python 3 verification script inside the task "
    "container to inspect deliverables, recompute calculations, check units, "
    "and validate schemas. Must NOT modify any deliverable files.",
    ["code"],
    code={"type": "string", "description": "Self-contained Python 3 verification script."},
    timeout_sec={"type": "integer", "description": "Timeout in seconds (default 120)."},
)
TOOL_READ_LOCAL_STATE = make_tool(
    "read_local_state",
    "Read a Step-0 harness state file (`communications_digest.md`, "
    "`project_manifest.json`, or `constraint_register.json`).",
    ["filename"],
    filename={"type": "string"},
)
TOOL_MCP_FIND = make_tool(
    "mcp_find",
    "Search task MCP app tools by keyword and inspect their parameter schemas.",
    ["query"],
    query={"type": "string"},
)
TOOL_MCP_CALL = make_tool(
    "mcp_call",
    "Invoke a task MCP app tool by its listed name (`<server>__<tool>`).",
    ["tool", "arguments"],
    tool={"type": "string"},
    arguments={"type": "object"},
)

# Local /opt/harness deterministic engineering tools (Phase 2)
TOOL_AUDIT_IFC = make_tool(
    "audit_ifc",
    "Deterministically audit an IFC4/BIM model in the serve container using "
    "IfcOpenShell: buildingSMART schema validation, spatial-tree hard-clash "
    "and clearance checks, and element/connectivity summary.",
    ["path"],
    path={"type": "string", "description": "Container path to .ifc file."},
    clearance_m={"type": "number", "description": "Minimum clearance tolerance in meters (default 0.0)."},
    check_schema={"type": "boolean", "description": "Run schema/Where-Rule validation (default true)."},
)
TOOL_ROUTE_AND_BUILD_IFC = make_tool(
    "route_and_build_ifc",
    "Deterministically route 3D collision-free orthogonal MEP runs (pipes, ducts, "
    "cable trays, conduits) via Minkowski-inflated 3D A* around structural/equipment "
    "obstacles, synthesize a schema-valid 3D solid IFC4 model (IfcExtrudedAreaSolid + "
    "IfcDistributionPort connectivity), run immediate `audit_ifc` self-verification, "
    "and write the `.ifc` model and/or self-contained `solution.py` directly into the task container.",
    ["params"],
    params={
        "type": "object",
        "description": (
            "Routing & BIM spec: {project_name, grid_step_m, clearance_m, "
            "base_ifc_path (optional existing container .ifc whose solid obstacles are auto-imported via OpenCASCADE), "
            "emit_imported_obstacles (bool, default true), "
            "storeys (optional [{name, elevation_m}]), "
            "obstacles: [{name, type, bbox_m: [x0,y0,z0,x1,y1,z1], emit_ifc, storey, properties}], "
            "boxes: [{name, ifc_class, bbox_m, is_obstacle, storey, properties}], "
            "routes: [{name, system (pipe|duct|cable_tray|conduit), start_xyz, end_xyz, "
            "diameter_m OR width_m+height_m, clearance_m, z_band_m, storey, properties, waypoints (optional)}], "
            "output_ifc_path, output_py_path}."
        ),
    },
)
TOOL_AUDIT_DXF = make_tool(
    "audit_dxf",
    "Run deterministic CAD DXF QA in `/opt/harness` (ezdxf): syntax/version audit, "
    "layer table, entity counts, block INSERT + ATTRIB extraction, exact 2D/3D "
    "bounding box, zero-length line check, and text/callout search.",
    ["path"],
    path={"type": "string", "description": "Container path to the .dxf file."},
    query={"type": "string", "description": "Optional case-insensitive text/block filter."},
)
TOOL_CALC_STRUCTURAL = make_tool(
    "calc_structural",
    "Run deterministic Structural, Geotechnical, and Hydraulic verification in "
    "`/opt/harness` (SciPy): beam V/M/deflection + DCR, ASCE 7 diaphragm shear & "
    "chord forces, Terzaghi/Meyerhof bearing + multi-layer 1D consolidation "
    "settlement, Manning open-channel/spillway weir flow, and Colebrook-White / "
    "Hazen-Williams pipe hydraulics + pump power.",
    ["action", "params"],
    action={
        "type": "string",
        "enum": [
            "beam_check",
            "diaphragm_shear",
            "footing_settlement",
            "open_channel_flow",
            "pipe_hydraulics",
            "frame_fea",
            "pipe_network",
        ],
    },
    params={"type": "object", "description": "Parameters for the selected action."},
)
TOOL_SOLVE_MILP = make_tool(
    "solve_discrete_opt",
    "Solve exact globally optimal discrete engineering selection / MILP problems "
    "(cable/equipment sizing with distinct-size cardinality caps `max_distinct_tags`, "
    "linear duct-bank/capacity constraints, or general MILP) via OR-Tools in `/opt/harness`.",
    ["action", "params"],
    action={"type": "string", "enum": ["discrete_assignment", "milp"]},
    params={"type": "object", "description": "Optimization model specification."},
)
TOOL_AUDIT_REGISTER = make_tool(
    "audit_register",
    "Run deterministic verbatim-citation & precision QA on a constraint register "
    "(.csv, .xlsx, .json, or .zip::member) against the project workspace corpus: "
    "detects duplicate IDs/rows, generic boilerplate, missing source files, and "
    "ungrounded rows before precision < 0.60 voids the register.",
    ["path"],
    path={"type": "string", "description": "Container path to constraint register (.csv, .xlsx, .json, or .zip::member)."},
    workspace_root={"type": "string", "description": "Workspace root directory to verify citations against (default '.')."},
)
TOOL_INSPECT_DRAWING = make_tool(
    "inspect_drawing",
    "Inspect engineering drawings (PDF, DXF, PNG, JPG, TIF) via coordinate-primed "
    "coarse-to-fine cropping, high-fidelity CAD rendering, and offline OCR in `/opt/harness`. "
    "Modes: 'index' (full-sheet text + normalized [x0,y0,x1,y1]), 'zones' (title block/notes/revisions), "
    "'auto_tiles' (overlapping 2x2..4x4 OCR/text tiles with exact bbox_norm for dense sheets), "
    "'crop' (high-res crop with alphanumeric grid + detailed OCR inside bbox_norm).",
    ["path", "mode"],
    path={"type": "string", "description": "Container path to PDF, DXF, or raster PNG/JPG drawing."},
    mode={"type": "string", "enum": ["index", "zones", "auto_tiles", "crop"]},
    page={"type": "integer", "description": "1-based PDF page number (default 1)."},
    bbox_norm={
        "type": "array",
        "items": {"type": "number"},
        "description": "Normalized [x0, y0, x1, y1] in [0, 1] for mode='crop'.",
    },
    dpi={"type": "integer", "description": "Render DPI for mode='crop' (default 250, max 300)."},
    cols={"type": "integer", "description": "Tile grid columns (1-4) for mode='auto_tiles' (default 2)."},
    rows={"type": "integer", "description": "Tile grid rows (1-4) for mode='auto_tiles' (default 2)."},
    query={"type": "string", "description": "Optional text filter for mode='index'/'auto_tiles'."},
)
TOOL_CALC_THERMAL = make_tool(
    "calc_thermal",
    "Run deterministic thermodynamic, fluid-property, and humid-air psychrometric "
    "calculations using CoolProp / HAPropsSI in `/opt/harness`.",
    ["action", "params"],
    action={
        "type": "string",
        "enum": ["props_si", "ha_props_si", "cooling_tower_check"],
    },
    params={"type": "object", "description": "Parameters for the selected thermal action."},
)
TOOL_CALC_ELECTRICAL = make_tool(
    "calc_electrical",
    "Run deterministic NEC/IEC electrical checks (SI & Imperial): voltage drop, "
    "ampacity derating, discrete minimum-cost cable sizing, plus industrial "
    "pandapower AC load flow (`power_flow`) and IEC 60909 3-phase short-circuit (`short_circuit`).",
    ["action", "params"],
    action={
        "type": "string",
        "enum": ["voltage_drop", "ampacity_derate", "optimize_cable_size", "power_flow", "short_circuit"],
    },
    params={"type": "object"},
)
TOOL_UNIT_CHECK = make_tool(
    "unit_check",
    "Verify dimensional consistency and convert physical quantities between SI "
    "and Imperial units using Pint in `/opt/harness`.",
    ["value", "from_unit", "to_unit"],
    value={"type": "number"},
    from_unit={"type": "string"},
    to_unit={"type": "string"},
)

# Structured Auditor submission tool
TOOL_SUBMIT_AUDIT = make_tool(
    "submit_audit_report",
    "Submit your final structured independent audit verdict. Call this ONLY "
    "after physically opening and verifying every deliverable and constraint.",
    ["overall_pass", "constraint_verdicts", "artifact_checks", "summary"],
    overall_pass={"type": "boolean"},
    objective_cost={
        "type": "number",
        "description": "Verified design cost/objective number if applicable, else null.",
    },
    constraint_verdicts={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "status": {"type": "string", "enum": ["audited_pass", "failed", "pending"]},
                "category": {"type": "string"},
                "description": {"type": "string"},
                "evidence": {"type": "string"},
                "failure_coordinates": {"type": "string"},
            },
            "required": ["id", "status", "evidence"],
        },
    },
    artifact_checks={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "exists": {"type": "boolean"},
                "status": {"type": "string", "enum": ["audited_pass", "failed"]},
                "notes": {"type": "string"},
            },
            "required": ["path", "exists", "status"],
        },
    },
    pe_rubric_gates={
        "type": "object",
        "description": "For rubric/hybrid tasks: pass/fail booleans for the 5 PE gates.",
    },
    critical_gaps={
        "type": "array",
        "items": {"type": "string"},
        "description": "Specific, actionable failures with exact file/cell/coordinate locations.",
    },
    summary={"type": "string"},
)


class ToolRouter:
  """Executes scoped container, MCP, and local `/opt/harness` tools safely."""

  def __init__(
      self,
      session: taskbridge.Session,
      state: ExternalState,
      mcp_servers: list[ManagedMCPServer],
      *,
      enable_eng_tools: bool = True,
      enable_blueprint_tool: bool = True,
  ) -> None:
    self.session = session
    self.state = state
    self.enable_eng_tools = enable_eng_tools
    self.enable_blueprint_tool = enable_blueprint_tool
    self.mcp_map: dict[str, tuple[ManagedMCPServer, dict[str, Any]]] = {}
    self.direct_mcp_schemas: list[dict[str, Any]] = []
    self.use_direct_mcp = False
    self._register_mcp(mcp_servers)

  def _register_mcp(self, servers: list[ManagedMCPServer]) -> None:
    for srv in servers:
      for t in srv.tools:
        raw = re.sub(r"[^A-Za-z0-9_-]", "_", f"{srv.name}__{t['name']}")
        name = _unique_name(raw, self.mcp_map)
        self.mcp_map[name] = (srv, t)

    if not self.mcp_map:
      return

    schemas = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": sanitize_utf8((t.get("description") or t["name"])[:600]),
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp_map.items()
    ]
    if len(schemas) <= MAX_DIRECT_MCP_TOOLS and len(json.dumps(schemas)) <= DIRECT_MCP_CHARS:
      self.direct_mcp_schemas = schemas
      self.use_direct_mcp = True

  def mcp_prompt_note(self) -> str:
    if not self.mcp_map:
      return ""
    if self.use_direct_mcp:
      return "\nTask MCP tools are exposed directly as `<server>__<tool>` functions."
    by_srv: dict[str, list[str]] = {}
    for name, (srv, _) in self.mcp_map.items():
      by_srv.setdefault(srv.name, []).append(name)
    listing = "\n".join(f"- {s}: {', '.join(names[:30])}" + (f" (+{len(names)-30} more)" if len(names) > 30 else "") for s, names in by_srv.items())
    return f"\nTask MCP tools are available via `mcp_find` and `mcp_call`:\n{listing}"

  def executor_tools(self) -> list[dict[str, Any]]:
    tools = [
        TOOL_BASH,
        TOOL_READ_FILE,
        TOOL_READ_DOCUMENT,
        TOOL_WRITE_FILE,
        TOOL_EDIT_FILE,
        TOOL_READ_LOCAL_STATE,
    ]
    if self.enable_eng_tools:
      tools.extend([
          TOOL_AUDIT_IFC,
          TOOL_ROUTE_AND_BUILD_IFC,
          TOOL_AUDIT_DXF,
          TOOL_AUDIT_REGISTER,
          TOOL_SOLVE_MILP,
          TOOL_CALC_THERMAL,
          TOOL_CALC_ELECTRICAL,
          TOOL_CALC_STRUCTURAL,
          TOOL_UNIT_CHECK,
      ])
    if self.enable_blueprint_tool:
      tools.append(TOOL_INSPECT_DRAWING)
    if self.mcp_map:
      if self.use_direct_mcp:
        tools.extend(self.direct_mcp_schemas)
      else:
        tools.extend([TOOL_MCP_FIND, TOOL_MCP_CALL])
    return tools

  def auditor_tools(self) -> list[dict[str, Any]]:
    """Strictly read-only toolset for the Blind Independent Auditor."""
    tools = [
        TOOL_READ_FILE,
        TOOL_READ_DOCUMENT,
        TOOL_VERIFY_PYTHON,
        TOOL_READ_LOCAL_STATE,
        TOOL_SUBMIT_AUDIT,
    ]
    if self.enable_eng_tools:
      tools.extend([
          TOOL_AUDIT_IFC,
          TOOL_AUDIT_DXF,
          TOOL_AUDIT_REGISTER,
          TOOL_SOLVE_MILP,
          TOOL_CALC_THERMAL,
          TOOL_CALC_ELECTRICAL,
          TOOL_CALC_STRUCTURAL,
          TOOL_UNIT_CHECK,
      ])
    if self.enable_blueprint_tool:
      tools.append(TOOL_INSPECT_DRAWING)
    if self.mcp_map:
      tools.extend([TOOL_MCP_FIND, TOOL_MCP_CALL])
    return tools

  def _find_mcp(self, query: str) -> str:
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def _score(item: tuple[str, tuple[ManagedMCPServer, dict[str, Any]]]) -> int:
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (query == name) * 100 + sum(w in name.lower() for w in words) * 3 + sum(w in text for w in words)

    best = [it for it in sorted(self.mcp_map.items(), key=_score, reverse=True)[:8] if _score(it) > 0]
    if not best:
      return f"No MCP tool matched {query!r}. Available servers: {sorted({s.name for s, _ in self.mcp_map.values()})}"
    out = [
        f"{name}: {sanitize_utf8((t.get('description') or '')[:350])}\nschema: {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    return clip("\n\n".join(out), 18_000)

  async def _read_container_bytes(
      self, container_path: str, *, max_bytes: int = 45_000_000
  ) -> bytes:
    """Reads a container file up to `max_bytes`, streaming >10 MB files in chunks safely."""
    try:
      return await self.session.read_file(container_path)
    except taskbridge.TaskError as exc:
      if "10 MB" not in str(exc) and "over the" not in str(exc):
        raise
    # Chunked base64 stream via session.exec for large (10..45 MB) PDFs/IFCs/DXFs/ZIPs
    size_res = await self.session.exec(
        f"python3 -c 'import os,sys; print(os.path.getsize(sys.argv[1]))' {json.dumps(container_path)}",
        timeout_sec=15,
    )
    total_sz = int((size_res.get("output") or "0").strip().splitlines()[-1])
    if total_sz > max_bytes:
      raise taskbridge.TaskError(
          f"{container_path} is {total_sz:,} bytes (exceeds {max_bytes:,}-byte safe mirror cap)"
      )
    buf = bytearray()
    chunk_sz = 2 * 1024 * 1024  # 2 MiB raw -> ~2.7 MiB base64 (well under 16 MiB frame limit)
    for offset in range(0, total_sz, chunk_sz):
      cmd = (
          "python3 -c 'import base64,sys; f=open(sys.argv[1],\"rb\"); "
          "f.seek(int(sys.argv[2])); sys.stdout.write(base64.b64encode(f.read(int(sys.argv[3]))).decode())' "
          f"{json.dumps(container_path)} {offset} {chunk_sz}"
      )
      res = await self.session.exec(cmd, timeout_sec=30)
      if res.get("exit_code") != 0:
        raise taskbridge.TaskError(f"chunk read failed at offset {offset}: {res.get('output', '')[:200]}")
      buf.extend(base64.b64decode((res.get("output") or "").strip()))
    return bytes(buf)

  async def _mirror_to_scratch(self, container_path: str) -> pathlib.Path:
    """Streams a container file (including >10 MB PDFs/IFCs) into serve-container `/tmp` scratch safely."""
    raw = await self._read_container_bytes(container_path)
    ext = pathlib.Path(container_path).suffix or ".bin"
    digest = hashlib.sha256(container_path.encode()).hexdigest()[:12]
    local_path = self.state.scratch_dir / f"mirror_{digest}{ext}"
    local_path.write_bytes(raw)
    return local_path

  async def execute(
      self,
      name: str,
      args: dict[str, Any],
      *,
      read_only: bool = False,
  ) -> tuple[str, list[dict[str, Any]] | None]:
    """Executes one tool call; returns `(text_result, optional_image_blocks)`."""
    try:
      if name == "read_local_state":
        fn = pathlib.Path(str(args.get("filename") or "")).name
        target = self.state.root / fn
        if not target.exists():
          return f"error: local state file '{fn}' not found", None
        return clip(target.read_text(encoding="utf-8", errors="replace"), 20_000), None

      if name == "read_file":
        path = str(args["path"])
        ext = pathlib.Path(path).suffix.lower()
        if ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"):
          return (
              f"'{path}' is a raster drawing image. Call `inspect_drawing(path='{path}', mode='index')` "
              "or `mode='crop'` to extract all coordinate-primed callouts and dimensions cleanly."
          ), None
        raw = await self.session.read_file(path)
        if ext in (".pdf", ".docx", ".xlsx", ".xlsm", ".zip", ".dxf", ".ifc", ".ply", ".las", ".dwg", ".rvt", ".bin"):
          return self._parse_doc_bytes(path, raw), None
        return clip(raw.decode("utf-8", "replace"), 24_000), None

      if name == "read_document":
        path = str(args["path"])
        raw = await self._read_container_bytes(path)
        return self._parse_doc_bytes(
            path,
            raw,
            pages=str(args.get("pages") or ""),
            sheet=str(args.get("sheet") or ""),
            zip_member=str(args.get("zip_member") or ""),
        ), None

      if name == "write_file":
        if read_only:
          return "error: write_file is forbidden in read-only Auditor mode", None
        path = str(args["path"])
        content = sanitize_utf8(str(args["content"]))
        size = await self.session.write_file(path, content, append=bool(args.get("append", False)))
        return f"wrote {size} bytes to {path}", None

      if name == "edit_file":
        if read_only:
          return "error: edit_file is forbidden in read-only Auditor mode", None
        path = str(args["path"])
        old_text = str(args["old_text"])
        new_text = sanitize_utf8(str(args["new_text"]))
        replace_all = bool(args.get("replace_all", False))
        text = (await self.session.read_file(path)).decode("utf-8", "replace")
        count = text.count(old_text)
        if count == 0:
          return f"error: old_text not found in {path}", None
        if count > 1 and not replace_all:
          return f"error: old_text occurs {count} times in {path}; set replace_all=true or pass more context", None
        updated = text.replace(old_text, new_text) if replace_all else text.replace(old_text, new_text, 1)
        size = await self.session.write_file(path, updated)
        return f"updated {path} ({size} bytes, {count if replace_all else 1} replacement(s))", None

      if name == "bash":
        if read_only:
          return "error: bash is forbidden in read-only Auditor mode; use verify_python", None
        cmd = sanitize_utf8(str(args["command"]))
        tsec = min(300, max(5, int(args.get("timeout_sec") or 120)))
        left = self.session.time_left()
        if left is not None:
          tsec = max(5, min(tsec, int(left - 180)))
        res = await self.session.exec(cmd, timeout_sec=tsec)
        prefix = f"exit_code={res.get('exit_code')}"
        if res.get("timed_out"):
          prefix += " (TIMED OUT)"
        return clip(f"{prefix}\n{res.get('output', '')}", 24_000), None

      if name == "verify_python":
        code = sanitize_utf8(str(args["code"]))
        tsec = min(240, max(5, int(args.get("timeout_sec") or 120)))
        cmd = f"python3 - <<'PLE_AUDIT_PY_EOF'\n{code}\nPLE_AUDIT_PY_EOF"
        res = await self.session.exec(cmd, timeout_sec=tsec)
        return clip(f"exit_code={res.get('exit_code')}\n{res.get('output', '')}", 24_000), None

      if name == "mcp_find":
        return self._find_mcp(str(args.get("query") or "")), None

      if name == "mcp_call":
        tname = str(args.get("tool") or "")
        targs = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
        return await self._call_mcp(tname, targs, read_only=read_only), None

      if name in self.mcp_map:
        return await self._call_mcp(name, args, read_only=read_only), None

      # Local /opt/harness deterministic engineering tools (Phase 2 modules)
      if name == "audit_ifc":
        return await self._run_audit_ifc(args), None

      if name == "route_and_build_ifc":
        if read_only:
          return "error: route_and_build_ifc is forbidden in read-only Auditor mode", None
        return await self._run_route_and_build_ifc(args), None

      if name == "audit_dxf":
        return await self._run_audit_dxf(args), None

      if name == "audit_register":
        return await self._run_audit_register(args), None

      if name == "solve_discrete_opt":
        return self._run_solve_milp(args), None

      if name == "inspect_drawing":
        return await self._run_inspect_drawing(args)

      if name == "calc_thermal":
        return self._run_calc_thermal(args), None

      if name == "calc_electrical":
        return self._run_calc_electrical(args), None

      if name == "calc_structural":
        return self._run_calc_structural(args), None

      if name == "unit_check":
        return self._run_unit_check(args), None

      return f"error: unknown tool '{name}'", None
    except asyncio.CancelledError:
      raise
    except Exception as exc:
      return f"error: {type(exc).__name__}: {exc}", None

  def _parse_doc_bytes(
      self,
      path: str,
      raw: bytes,
      *,
      pages: str = "",
      sheet: str = "",
      zip_member: str = "",
  ) -> str:
    try:
      from harness.engineering import doc_reader as mod
      res = mod.read_document_bytes(
          path, raw, pages=pages, sheet=sheet, zip_member=zip_member
      )
      return clip(json.dumps(res, indent=2, ensure_ascii=False), 24_000)
    except ImportError as exc:
      return f"error: doc_reader unavailable ({exc})"

  async def _call_mcp(
      self, name: str, arguments: dict[str, Any], *, read_only: bool
  ) -> str:
    entry = self.mcp_map.get(name)
    if entry is None:
      return f"error: unknown MCP tool '{name}'"
    srv, tool_def = entry
    raw_name = tool_def["name"]
    if read_only and MUTATING_TOOL_RE.search(raw_name):
      return f"error: mutating MCP tool '{name}' is blocked in read-only Auditor mode"
    return await srv.call_text(raw_name, arguments)

  async def _run_route_and_build_ifc(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import ifc_builder as mod
    except ImportError as exc:
      return f"error: ifc_builder module unavailable ({exc})"
    params = args.get("params") if isinstance(args.get("params"), dict) else args
    scratch_ifc = self.state.scratch_dir / f"built_{hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()[:10]}.ifc"
    mirrored_base = None
    try:
      base_ref = params.get("base_ifc_path")
      if base_ref:
        mirrored_base = await self._mirror_to_scratch(str(base_ref))
      summary, ifc_bytes, py_source = mod.route_and_build_ifc(
          params,
          str(scratch_ifc),
          local_base_ifc_path=str(mirrored_base) if mirrored_base else None,
      )
      written: list[str] = []
      out_ifc = params.get("output_ifc_path")
      if out_ifc and ifc_bytes is not None:
        ifc_text = ifc_bytes.decode("utf-8", "replace")
        sz = await self.session.write_file(str(out_ifc), ifc_text)
        written.append(f"{out_ifc} ({sz:,} bytes)")
      out_py = params.get("output_py_path")
      if out_py and py_source is not None:
        sz = await self.session.write_file(str(out_py), sanitize_utf8(py_source))
        written.append(f"{out_py} ({sz:,} bytes)")
      summary["written_to_container"] = written
      return clip(json.dumps(summary, indent=2, ensure_ascii=False), 20_000)
    finally:
      if scratch_ifc.exists():
        scratch_ifc.unlink(missing_ok=True)
      if mirrored_base and mirrored_base.exists():
        mirrored_base.unlink(missing_ok=True)
      gc.collect()

  async def _run_audit_dxf(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import audit_dxf as mod
    except ImportError as exc:
      return f"error: audit_dxf module unavailable ({exc})"
    local_path = None
    try:
      local_path = await self._mirror_to_scratch(str(args["path"]))
      result = mod.audit_dxf_file(
          str(local_path),
          query=str(args.get("query") or ""),
      )
      return clip(json.dumps(result, indent=2, ensure_ascii=False), 20_000)
    finally:
      if local_path and local_path.exists():
        local_path.unlink(missing_ok=True)
      gc.collect()

  async def _run_audit_ifc(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import audit_ifc as mod
    except ImportError as exc:
      return f"error: audit_ifc module unavailable ({exc})"
    local_path = None
    try:
      local_path = await self._mirror_to_scratch(str(args["path"]))
      result = mod.audit_ifc_file(
          str(local_path),
          clearance_m=float(args.get("clearance_m") or 0.0),
          check_schema=bool(args.get("check_schema", True)),
      )
      return clip(json.dumps(result, indent=2, ensure_ascii=False), 20_000)
    finally:
      if local_path and local_path.exists():
        local_path.unlink(missing_ok=True)
      gc.collect()

  async def _run_inspect_drawing(
      self, args: dict[str, Any]
  ) -> tuple[str, list[dict[str, Any]] | None]:
    try:
      from harness.engineering import blueprint_tool as mod
    except ImportError as exc:
      return f"error: blueprint_tool unavailable ({exc})", None
    local_path = None
    try:
      local_path = await self._mirror_to_scratch(str(args["path"]))
      mode = str(args.get("mode") or "index")
      page = int(args.get("page") or 1)
      if mode == "index":
        res = mod.extract_vector_index(
            str(local_path), page=page, query=str(args.get("query") or "")
        )
        return clip(json.dumps(res, indent=2, ensure_ascii=False), 20_000), None
      if mode == "zones":
        res = mod.extract_layout_zones(str(local_path), page=page)
        return clip(json.dumps(res, indent=2, ensure_ascii=False), 20_000), None
      if mode == "auto_tiles":
        res = mod.extract_auto_tiles(
            str(local_path),
            page=page,
            cols=int(args.get("cols") or 2),
            rows=int(args.get("rows") or 2),
            query=str(args.get("query") or ""),
        )
        return clip(json.dumps(res, indent=2, ensure_ascii=False), 24_000), None
      if mode == "crop":
        bbox = args.get("bbox_norm") or [0.0, 0.0, 1.0, 1.0]
        dpi = min(300, max(100, int(args.get("dpi") or 250)))
        text_summary, png_bytes = mod.render_grid_crop(
            str(local_path), page=page, bbox_norm=bbox, dpi=dpi, max_bytes=MAX_IMAGE_BYTES
        )
        if os.environ.get("MULTIMODAL_IMAGES", "1").strip().lower() in ("0", "false", "no"):
          return text_summary, None
        img_b64 = base64.b64encode(png_bytes).decode("ascii")
        blocks = [
            {"type": "text", "text": text_summary},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}},
        ]
        return text_summary, blocks
      return f"error: unsupported inspect_drawing mode '{mode}'", None
    finally:
      if local_path and local_path.exists():
        local_path.unlink(missing_ok=True)
      gc.collect()

  async def _run_audit_register(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import register_audit as mod
    except ImportError as exc:
      return f"error: register_audit unavailable ({exc})"
    script = mod.build_container_audit_script(
        str(args["path"]),
        str(args.get("workspace_root") or self.session.workdir or "."),
    )
    cmd = f"python3 - <<'PLE_REGAUDIT_EOF'\n{script}\nPLE_REGAUDIT_EOF"
    res = await self.session.exec(cmd, timeout_sec=60)
    return clip(str(res.get("output") or ""), 20_000)

  def _run_solve_milp(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import optimize_milp as mod
    except ImportError as exc:
      return f"error: optimize_milp unavailable ({exc})"
    res = mod.run_opt_action(str(args["action"]), args.get("params") or {})
    return clip(json.dumps(res, indent=2, ensure_ascii=False), 20_000)

  def _run_calc_thermal(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import audit_thermal as mod
    except ImportError as exc:
      return f"error: audit_thermal unavailable ({exc})"
    res = mod.run_thermal_action(str(args["action"]), args.get("params") or {})
    return clip(json.dumps(res, indent=2, ensure_ascii=False), 16_000)

  def _run_calc_electrical(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import audit_electrical as mod
    except ImportError as exc:
      return f"error: audit_electrical unavailable ({exc})"
    res = mod.run_electrical_action(str(args["action"]), args.get("params") or {})
    return clip(json.dumps(res, indent=2, ensure_ascii=False), 16_000)

  def _run_calc_structural(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import audit_structural as mod
    except ImportError as exc:
      return f"error: audit_structural unavailable ({exc})"
    res = mod.run_structural_action(str(args["action"]), args.get("params") or {})
    return clip(json.dumps(res, indent=2, ensure_ascii=False), 16_000)

  def _run_unit_check(self, args: dict[str, Any]) -> str:
    try:
      from harness.engineering import unit_guard as mod
    except ImportError as exc:
      return f"error: unit_guard unavailable ({exc})"
    res = mod.convert_and_check(
        float(args["value"]), str(args["from_unit"]), str(args["to_unit"])
    )
    return json.dumps(res, indent=2, ensure_ascii=False)

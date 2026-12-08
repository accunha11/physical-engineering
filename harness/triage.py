"""Step-0 zero-token corpus triage, MCP harvester, and task regime classifier.

Implements:
- Pillar 4 (Zero-Token Corpus Triage): single deterministic Python scan inside the
  task container producing a compact 2-4 KB Project Manifest before turn 1.
- Pillar 5 (Mandatory Step-0 MCP Harvest): enumerates all `Session.mcp_servers`,
  safely invokes read-only listing tools, and compiles a chronological
  `communications_digest.md` before planning begins.
- Section 2 (Step-0 Task Regime Classifier): routes tasks into
  `programmatic-optimization`, `rubric-deliverable`, or `hybrid` tracks using
  generalizable workspace and instruction signals (never task IDs).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import pathlib
import re
from typing import Any

import taskbridge

from harness.llm_client import sanitize_utf8

# Safe read-only MCP tool name prefixes/patterns for automatic Step-0 harvesting.
READONLY_TOOL_RE = re.compile(
    r"(?:^|_)(?:list|get|read|fetch|search|find|inbox|messages|emails|threads|"
    r"channels|events|calendar|tickets|cases|records|issues|tasks|projects|"
    r"documents|files|folders|sheets|notes|summary|status)(?:$|_)",
    re.I,
)
MUTATING_TOOL_RE = re.compile(
    r"(?:^|_)(?:create|add|new|send|reply|post|write|edit|update|patch|put|"
    r"delete|remove|rm|drop|close|open|assign|approve|reject|submit|upload|"
    r"move|copy|rename|set|mark|archive|comment|schedule|book|cancel)(?:$|_)",
    re.I,
)

# Self-contained Python 3 scanner executed inside the task container (stdlib only
# with opportunistic metadata extraction if pypdf/fitz/openpyxl exist).
TRIAGE_SCRIPT = r"""
import csv, hashlib, json, os, pathlib, re, zipfile, xml.etree.ElementTree as ET

roots = []
cwd = pathlib.Path(os.getcwd())
roots.append(cwd)
for extra in (pathlib.Path("/app/files"), pathlib.Path("/filesystem"), pathlib.Path("/app")):
    if extra.exists() and extra.is_dir() and all(not (extra == r or extra in r.parents or r in extra.parents) for r in roots):
        roots.append(extra)

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".cache", "proc", "sys", "dev"}
files = []
ext_counts = {}
output_initial_hashes = {}
for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            p = pathlib.Path(dirpath) / fn
            try:
                st = p.stat()
            except OSError:
                continue
            if "/output/" in str(p).lower() and st.st_size < 1_000_000:
                try:
                    output_initial_hashes[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
                except Exception:
                    pass
            ext = p.suffix.lower() or "(noext)"
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
            meta = {}
            if ext == ".csv" and st.st_size < 5_000_000:
                try:
                    with p.open("r", encoding="utf-8", errors="replace", newline="") as f:
                        row = next(csv.reader(f), None)
                    if row:
                        meta["cols"] = [c[:40] for c in row[:15]]
                except Exception:
                    pass
            elif ext == ".xlsx" and st.st_size < 25_000_000:
                try:
                    with zipfile.ZipFile(p) as zf:
                        if "xl/workbook.xml" in zf.namelist():
                            tree = ET.fromstring(zf.read("xl/workbook.xml"))
                            sheets = [el.attrib.get("name", "") for el in tree.iter() if el.tag.endswith("}sheet") or el.tag == "sheet"]
                            if sheets:
                                meta["sheets"] = sheets[:15]
                except Exception:
                    pass
            elif ext == ".pdf" and st.st_size < 50_000_000:
                try:
                    raw = p.read_bytes()
                    pages = len(re.findall(rb"/Type\s*/Page\b", raw))
                    if pages:
                        meta["pages_est"] = pages
                except Exception:
                    pass
            elif ext == ".ifc" and st.st_size < 100_000_000:
                try:
                    head = p.read_bytes()[:4096].decode("latin-1", "replace")
                    m = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", head)
                    if m:
                        meta["schema"] = m.group(1)
                except Exception:
                    pass
            elif ext == ".json" and st.st_size < 2_000_000:
                try:
                    obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(obj, dict):
                        meta["keys"] = list(obj.keys())[:12]
                    elif isinstance(obj, list):
                        meta["items"] = len(obj)
                except Exception:
                    pass
            elif ext == ".zip" and st.st_size < 100_000_000:
                try:
                    with zipfile.ZipFile(p) as zf:
                        names = [zi.filename for zi in zf.infolist() if not zi.is_dir()]
                        meta["zip_members"] = names[:12]
                        if len(names) > 12:
                            meta["zip_total"] = len(names)
                except Exception:
                    pass
            elif ext == ".docx" and st.st_size < 25_000_000:
                try:
                    with zipfile.ZipFile(p) as zf:
                        if "word/document.xml" in zf.namelist():
                            xml_txt = zf.read("word/document.xml").decode("utf-8", errors="replace")
                            meta["paragraphs_est"] = xml_txt.count("<w:p")
                            meta["tables_est"] = xml_txt.count("<w:tbl")
                except Exception:
                    pass
            elif ext == ".dxf" and st.st_size < 50_000_000:
                try:
                    head = p.read_bytes()[:4096].decode("latin-1", "replace")
                    m = re.search(r"AC10\d\d", head)
                    if m:
                        meta["dxf_ver"] = m.group(0)
                except Exception:
                    pass
            files.append({
                "path": str(p),
                "size": st.st_size,
                "ext": ext,
                **({"meta": meta} if meta else {}),
            })
            if len(files) >= 400:
                break
        if len(files) >= 400:
            break

pkgs = {}
for mod in ("numpy", "scipy", "pandas", "openpyxl", "pypdf", "fitz", "pdfplumber", "docx", "ezdxf", "ifcopenshell", "CoolProp", "pint", "pulp", "ortools"):
    try:
        __import__(mod)
        pkgs[mod] = True
    except Exception:
        pass

print(json.dumps({
    "cwd": str(cwd),
    "roots": [str(r) for r in roots],
    "total_files": len(files),
    "ext_counts": ext_counts,
    "container_packages": sorted(pkgs.keys()),
    "output_initial_hashes": output_initial_hashes,
    "files": files[:180],
}, ensure_ascii=False))
""".strip()


class ManagedMCPServer(taskbridge.MCPClient):
  """MCPClient wrapper keeping discovered tool definitions and call formatting."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="ple-mea-harness")
    self.name: str = str(spec.get("name") or "mcp")
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    await self.initialize()
    self.tools = await self.list_tools()

  async def call_text(
      self, name: str, arguments: dict[str, Any], max_chars: int = 24_000
  ) -> str:
    result = await self.call_tool(name, arguments)
    parts: list[str] = []
    content = result.get("content") if isinstance(result.get("content"), list) else []
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(json.dumps(item.get("resource"), ensure_ascii=False)[:max_chars])
      elif kind == "resource_link":
        parts.append(json.dumps(item, ensure_ascii=False)[:max_chars])
      else:
        parts.append(f"[{kind or 'unknown'} content]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = sanitize_utf8("\n".join(parts) or "(no content)")
    if len(text) > max_chars:
      text = text[:max_chars] + f"\n[... truncated {len(text) - max_chars} chars ...]"
    return f"error: {text}" if result.get("isError") else text


@dataclasses.dataclass
class TriageResult:
  """Output of Step-0 deterministic triage, MCP harvest, and regime routing."""

  manifest_json: dict[str, Any]
  manifest_text: str
  mcp_servers: list[ManagedMCPServer]
  mcp_digest_text: str
  mcp_digest_path: pathlib.Path | None
  regime: str  # programmatic-optimization | rubric-deliverable | hybrid
  regime_rationale: str


def _format_manifest(data: dict[str, Any], max_chars: int = 4000) -> str:
  """Formats scanned workspace metadata into a compact 2-4 KB Project Manifest."""
  lines = [
      f"Working directory: {data.get('cwd', '/app')}",
      f"Total indexed files: {data.get('total_files', 0)} | "
      f"Extensions: {json.dumps(data.get('ext_counts') or {})}",
  ]
  pkgs = data.get("container_packages") or []
  if pkgs:
    lines.append(f"Task-container Python packages: {', '.join(pkgs)}")
  lines.append("\nFiles:")
  for f in data.get("files") or []:
    size_kb = f["size"] / 1024.0
    size_str = f"{size_kb:.1f}KB" if size_kb < 1024 else f"{size_kb / 1024.0:.2f}MB"
    meta_str = ""
    meta = f.get("meta")
    if isinstance(meta, dict) and meta:
      meta_str = " " + json.dumps(meta, ensure_ascii=False)
    entry = f"- {f['path']} ({size_str}){meta_str}"
    if sum(len(x) + 1 for x in lines) + len(entry) > max_chars - 120:
      lines.append(f"... ({len(data.get('files') or []) - len(lines) + 4} more files omitted; use bash/find to inspect)")
      break
    lines.append(entry)
  return "\n".join(lines)


async def build_project_manifest(session: taskbridge.Session) -> tuple[dict[str, Any], str]:
  """Runs deterministic zero-token workspace triage in the task container."""
  cmd = f"python3 - <<'PLE_TRIAGE_EOF'\n{TRIAGE_SCRIPT}\nPLE_TRIAGE_EOF"
  try:
    res = await session.exec(cmd, timeout_sec=60)
    raw = sanitize_utf8(res.get("output") or "").strip()
    start = raw.find("{")
    data = json.loads(raw[start:]) if start >= 0 else {}
  except Exception as exc:
    data = {"cwd": session.workdir, "total_files": 0, "files": [], "error": str(exc)}
  return data, _format_manifest(data)


def _is_safe_harvest_tool(tool_def: dict[str, Any]) -> bool:
  """True iff an MCP tool appears read-only and requires zero mandatory args."""
  name = str(tool_def.get("name") or "")
  if not name or MUTATING_TOOL_RE.search(name):
    return False
  if not READONLY_TOOL_RE.search(name):
    return False
  schema = tool_def.get("inputSchema") or {}
  required = schema.get("required") or []
  return len(required) == 0


async def harvest_mcp_servers(
    session: taskbridge.Session,
    output_dir: pathlib.Path,
    *,
    enable_harvest: bool = True,
) -> tuple[list[ManagedMCPServer], str, pathlib.Path | None]:
  """Connects to all task MCP servers and harvests read-only communications/records."""
  servers: list[ManagedMCPServer] = []
  for spec in session.mcp_servers:
    srv = ManagedMCPServer(session, spec)
    try:
      await srv.start()
      servers.append(srv)
      await session.log(f"triage: connected MCP server '{srv.name}' ({len(srv.tools)} tools)")
    except Exception as exc:
      await session.log(f"triage: MCP server '{srv.name}' failed to init: {exc}")

  if not servers:
    return [], "", None

  digest_sections: list[str] = ["# Step-0 MCP Communications & Workspace Digest\n"]
  catalog_lines: list[str] = []
  for srv in servers:
    tool_names = [t["name"] for t in srv.tools]
    catalog_lines.append(f"- `{srv.name}` ({len(tool_names)} tools): {', '.join(tool_names[:40])}"
                         + (f" ... (+{len(tool_names) - 40} more)" if len(tool_names) > 40 else ""))

  digest_sections.append("## Discovered MCP Servers\n" + "\n".join(catalog_lines) + "\n")

  if enable_harvest:
    harvested_count = 0
    for srv in servers:
      candidates = [t for t in srv.tools if _is_safe_harvest_tool(t)][:12]
      for tool_def in candidates:
        tname = tool_def["name"]
        try:
          res_text = await asyncio.wait_for(srv.call_text(tname, {}, max_chars=8000), timeout=30)
          if res_text and not res_text.startswith("error:"):
            digest_sections.append(f"## {srv.name}.{tname}()\n```\n{res_text[:6000]}\n```\n")
            harvested_count += 1
        except Exception as exc:
          await session.log(f"triage: skip harvest {srv.name}.{tname}: {exc}")
    await session.log(f"triage: harvested {harvested_count} read-only MCP endpoints")

  full_digest = "\n".join(digest_sections)
  digest_path = output_dir / "communications_digest.md"
  digest_path.write_text(full_digest, encoding="utf-8")

  # Compact preview for the immutable prompt prefix (cap at 5,500 chars)
  preview = full_digest
  if len(preview) > 5500:
    preview = (
        preview[:5000]
        + f"\n\n[... digest truncated at 5,000 chars; full {len(full_digest):,}-char digest "
        "available via read_local_state('communications_digest.md') ...]"
    )
  return servers, preview, digest_path


def classify_task_regime(
    instruction: str,
    manifest: dict[str, Any],
    mcp_servers: list[ManagedMCPServer],
) -> tuple[str, str]:
  """Classifies task into programmatic-optimization, rubric-deliverable, or hybrid."""
  low = instruction.lower()
  exts = manifest.get("ext_counts") or {}

  prog_signals: list[str] = []
  rubric_signals: list[str] = []

  if any(k in low for k in (".ifc", "ifc4", "clash-free", "clash free", "solution.py", "model.ifc")):
    prog_signals.append("IFC/geometric model deliverable")
  if any(k in low for k in ("minimize cost", "lowest cost", "life-cycle cost", "life cycle cost", "lcc", "bill of materials", "priced bom", "cost workbook", "cable schedule", "wire schedule", "sizing", "diaphragm", "shear", "roof deck")):
    prog_signals.append("quantitative sizing/cost optimization")
  if any(k in low for k in ("submission.zip", ".xlsx", ".csv", ".json")):
    prog_signals.append("structured/zip/spreadsheet deliverable")
  if exts.get(".ifc") or exts.get(".dxf") or exts.get(".xlsx"):
    prog_signals.append(f"CAD/BIM/sheet inputs ({', '.join(k for k in ('.ifc', '.dxf', '.xlsx') if exts.get(k))})")

  if mcp_servers:
    rubric_signals.append(f"{len(mcp_servers)} task-local MCP app server(s)")
  if any(k in low for k in ("memo", "memorandum", "disposition", "plan-check", "plan check", "comment", "reply", "response", "work package", "acceptance record", "validation", "specification", "division 26", "design basis", "constraint register", "peer-review", "permission to operate", "backfeed")):
    rubric_signals.append("PE narrative/regulatory deliverable")
  if any(k in low for k in (".docx", ".pdf", "word document", "signed")):
    rubric_signals.append("document/report deliverable")

  if prog_signals and rubric_signals:
    return "hybrid", f"Both programmatic ({'; '.join(prog_signals)}) and rubric ({'; '.join(rubric_signals)}) signals"
  if prog_signals and not rubric_signals:
    return "programmatic-optimization", "; ".join(prog_signals)
  if rubric_signals and not prog_signals:
    return "rubric-deliverable", "; ".join(rubric_signals)
  return "hybrid", "Default balanced track (verify both quantitative constraints and narrative clarity)"


async def run_step0_triage(
    session: taskbridge.Session,
    output_dir: pathlib.Path,
    *,
    enable_mcp_harvest: bool = True,
) -> TriageResult:
  """Executes full Step-0 triage in parallel (Manifest + MCP Harvest + Regime)."""
  (manifest_json, manifest_text), (mcp_servers, mcp_digest, digest_path) = (
      await asyncio.gather(
          build_project_manifest(session),
          harvest_mcp_servers(session, output_dir, enable_harvest=enable_mcp_harvest),
      )
  )
  regime, rationale = classify_task_regime(
      session.instruction, manifest_json, mcp_servers
  )
  (output_dir / "project_manifest.json").write_text(
      json.dumps(manifest_json, indent=2, ensure_ascii=False), encoding="utf-8"
  )
  await session.log(
      f"triage: regime={regime} | files={manifest_json.get('total_files', 0)} | "
      f"mcp_servers={len(mcp_servers)}"
  )
  return TriageResult(
      manifest_json=manifest_json,
      manifest_text=manifest_text,
      mcp_servers=mcp_servers,
      mcp_digest_text=mcp_digest,
      mcp_digest_path=digest_path,
      regime=regime,
      regime_rationale=rationale,
  )

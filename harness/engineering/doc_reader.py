"""Unified deterministic document & archive reader inside `/opt/harness`.

Parses PDF (`pymupdf`), XLSX (`openpyxl`), DOCX (`python-docx`), DXF (`ezdxf`),
and ZIP archives inside the serve container so Executor and Blind Auditor never
fail on missing container libraries (`PyPDF2`, `openpyxl`, `python-docx`) or
dump raw binary bytes into the LLM context.
"""

from __future__ import annotations

import io
import json
import pathlib
import zipfile
from typing import Any

import docx
import ezdxf
import openpyxl
import pymupdf

BINARY_DOC_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".xlsm", ".zip", ".dxf"})
UNSUPPORTED_BINARY_EXTS = frozenset({
    ".ply", ".las", ".laz", ".png", ".jpg", ".jpeg", ".tif", ".tiff",
    ".bmp", ".gif", ".dwg", ".rvt", ".exe", ".so", ".bin", ".tar", ".gz",
})


def _read_pdf_bytes(data: bytes, pages: str = "", max_chars: int = 20_000) -> dict[str, Any]:
  doc = pymupdf.open(stream=data, filetype="pdf")
  try:
    total = len(doc)
    selected: list[int] = []
    if pages.strip():
      for part in pages.split(","):
        part = part.strip()
        if "-" in part:
          a, b = part.split("-", 1)
          lo, hi = max(1, int(a)), min(total, int(b))
          selected.extend(range(lo - 1, hi))
        elif part.isdigit():
          p = int(part)
          if 1 <= p <= total:
            selected.append(p - 1)
    if not selected:
      selected = list(range(min(total, 15)))
    chunks: list[str] = []
    used = 0
    for idx in selected:
      txt = doc[idx].get_text("text").strip()
      block = f"--- Page {idx + 1}/{total} ---\n{txt}"
      if used + len(block) > max_chars:
        chunks.append(block[: max(200, max_chars - used)] + "\n[... truncated ...]")
        break
      chunks.append(block)
      used += len(block)
    return {
        "ok": True,
        "format": "pdf",
        "total_pages": total,
        "pages_read": [i + 1 for i in selected],
        "text": "\n\n".join(chunks),
    }
  finally:
    doc.close()


def _read_xlsx_bytes(
    data: bytes, sheet: str = "", max_rows: int = 80
) -> dict[str, Any]:
  wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
  try:
    names = list(wb.sheetnames)
    targets = [sheet] if sheet and sheet in names else names[:6]
    sheets_out: dict[str, Any] = {}
    for sname in targets:
      ws = wb[sname]
      rows: list[list[Any]] = []
      total_rows = 0
      for r in ws.iter_rows(values_only=True):
        total_rows += 1
        if len(rows) < max_rows and any(v is not None for v in r):
          rows.append([str(v)[:120] if v is not None else "" for v in r[:20]])
      sheets_out[sname] = {
          "total_rows": total_rows,
          "non_empty_sampled": len(rows),
          "rows": rows,
      }
    return {
        "ok": True,
        "format": "xlsx",
        "sheet_names": names,
        "sheets": sheets_out,
    }
  finally:
    wb.close()


def _read_docx_bytes(data: bytes, max_chars: int = 20_000) -> dict[str, Any]:
  d = docx.Document(io.BytesIO(data))
  parts: list[str] = []
  for p in d.paragraphs:
    t = p.text.strip()
    if t:
      parts.append(t)
  tables_out: list[list[list[str]]] = []
  for tbl in d.tables[:15]:
    rows = [[cell.text.strip()[:120] for cell in row.cells[:15]] for row in tbl.rows[:40]]
    tables_out.append(rows)
  text = "\n".join(parts)
  if len(text) > max_chars:
    text = text[:max_chars] + f"\n[... truncated {len(text) - max_chars} chars ...]"
  return {
      "ok": True,
      "format": "docx",
      "paragraphs": len(parts),
      "table_count": len(d.tables),
      "text": text,
      "tables": tables_out,
  }


def _read_dxf_bytes(data: bytes) -> dict[str, Any]:
  stream = io.StringIO(data.decode("utf-8", "replace"))
  doc = ezdxf.read(stream)
  msp = doc.modelspace()
  layers: dict[str, int] = {}
  texts: list[dict[str, Any]] = []
  for ent in msp:
    lay = getattr(ent.dxf, "layer", "0")
    layers[lay] = layers.get(lay, 0) + 1
    et = ent.dxftype()
    if et in ("TEXT", "MTEXT", "ATTRIB"):
      t = ent.plain_text() if et == "MTEXT" else str(getattr(ent.dxf, "text", ""))
      ins = getattr(ent.dxf, "insert", None)
      xy = [round(float(ins.x), 3), round(float(ins.y), 3)] if ins is not None else None
      texts.append({"layer": lay, "type": et, "text": t[:200], "xy": xy})
  return {
      "ok": True,
      "format": "dxf",
      "dxf_version": doc.dxfversion,
      "total_entities": sum(layers.values()),
      "layers": dict(sorted(layers.items(), key=lambda kv: -kv[1])[:40]),
      "text_entities": texts[:120],
  }


def read_document_bytes(
    filename: str,
    data: bytes,
    *,
    pages: str = "",
    sheet: str = "",
    zip_member: str = "",
) -> dict[str, Any]:
  """Parses PDF, XLSX, DOCX, DXF, or ZIP bytes cleanly."""
  ext = pathlib.Path(filename).suffix.lower()
  try:
    if ext == ".zip":
      with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = [
            {"name": info.filename, "size": info.file_size}
            for info in zf.infolist()
            if not info.is_dir()
        ]
        if zip_member:
          if zip_member not in zf.namelist():
            return {
                "ok": False,
                "error": f"zip_member '{zip_member}' not in archive",
                "members": members,
            }
          inner = zf.read(zip_member)
          inner_res = read_document_bytes(
              zip_member, inner, pages=pages, sheet=sheet
          )
          return {"ok": True, "format": "zip_member", "member": zip_member, "content": inner_res}
        return {"ok": True, "format": "zip", "member_count": len(members), "members": members}

    if ext == ".pdf":
      return _read_pdf_bytes(data, pages=pages)
    if ext in (".xlsx", ".xlsm"):
      return _read_xlsx_bytes(data, sheet=sheet)
    if ext == ".docx":
      return _read_docx_bytes(data)
    if ext == ".dxf":
      return _read_dxf_bytes(data)
    if ext == ".ifc":
      return {
          "ok": False,
          "error": "IFC is a BIM geometry file; call `audit_ifc(path)` instead of `read_file`.",
      }
    if ext in UNSUPPORTED_BINARY_EXTS:
      return {
          "ok": False,
          "error": f"Binary file '{ext}' ({len(data):,} bytes) cannot be read as UTF-8 text; inspect with python3 via `bash` or `verify_python`.",
      }
    return {
        "ok": True,
        "format": "text",
        "size": len(data),
        "text": data.decode("utf-8", "replace")[:24_000],
    }
  except Exception as exc:
    return {"ok": False, "format": ext, "error": f"{type(exc).__name__}: {exc}"}

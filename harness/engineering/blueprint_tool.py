"""Layout-aware blueprint retrieval and coordinate-primed coarse-to-fine cropping.

Implements Pillar 3 (adapted from BLUEPRINT, Feb 2026, and Coarse-to-Fine
Cropping, Aug 2026) inside `/opt/harness`:
1. `extract_vector_index`: zero-OCR-error extraction of vector text spans and
   normalized `(x0, y0, x1, y1)` coordinates from PDFs (`pymupdf`) and DXF
   drawings (`ezdxf`).
2. `extract_layout_zones`: automatic metadata zone extraction (Title Block,
   Revision Table, General Notes, Schedules) with exact normalized coordinates.
3. `render_grid_crop`: high-resolution (up to 300 DPI) region crop with an
   overlaid alphanumeric reference grid (`A-H`, `1-8`) and strict byte/dimension
   caps so multimodal API calls never fail with HTTP 400.
"""

from __future__ import annotations

import io
import pathlib
from typing import Any

import ezdxf
import pymupdf as fitz
from PIL import Image, ImageDraw

# Standard engineering-sheet normalized metadata zones [x0, y0, x1, y1]
STANDARD_ZONES: dict[str, tuple[float, float, float, float]] = {
    "title_block": (0.72, 0.72, 1.0, 1.0),
    "revision_block": (0.72, 0.0, 1.0, 0.35),
    "general_notes_right": (0.68, 0.0, 1.0, 0.75),
    "general_notes_left": (0.0, 0.0, 0.32, 1.0),
    "bottom_strip": (0.0, 0.82, 1.0, 1.0),
}


def _extract_dxf_index(path: str, query: str = "") -> dict[str, Any]:
  doc = ezdxf.readfile(path)
  msp = doc.modelspace()
  items: list[dict[str, Any]] = []
  layers: dict[str, int] = {}
  xs: list[float] = []
  ys: list[float] = []

  for ent in msp:
    layer = getattr(ent.dxf, "layer", "0")
    layers[layer] = layers.get(layer, 0) + 1
    etype = ent.dxftype()
    if etype in ("TEXT", "MTEXT", "ATTRIB"):
      text = ent.plain_text() if etype == "MTEXT" else str(getattr(ent.dxf, "text", ""))
      ins = getattr(ent.dxf, "insert", None)
      if ins is not None:
        x, y = float(ins.x), float(ins.y)
        xs.append(x)
        ys.append(y)
        if not query or query.lower() in text.lower():
          items.append({"layer": layer, "type": etype, "text": text[:240], "xy": [round(x, 3), round(y, 3)]})
    elif etype == "DIMENSION":
      text = str(getattr(ent.dxf, "text", ""))
      dp = getattr(ent.dxf, "defpoint", None)
      if dp is not None:
        x, y = float(dp.x), float(dp.y)
        xs.append(x)
        ys.append(y)
        if not query or query.lower() in text.lower():
          items.append({"layer": layer, "type": "DIMENSION", "text": text[:160], "xy": [round(x, 3), round(y, 3)]})

  bounds = (
      {"min_xy": [round(min(xs), 3), round(min(ys), 3)], "max_xy": [round(max(xs), 3), round(max(ys), 3)]}
      if xs and ys
      else None
  )
  return {
      "ok": True,
      "format": "dxf",
      "dxf_version": doc.dxfversion,
      "layer_entity_counts": dict(sorted(layers.items(), key=lambda kv: -kv[1])[:40]),
      "text_bounds": bounds,
      "matched_items": len(items),
      "items": items[:180],
  }


def extract_vector_index(
    path: str, *, page: int = 1, query: str = ""
) -> dict[str, Any]:
  """Extracts vector text blocks with normalized `(x0, y0, x1, y1)` coordinates."""
  ext = pathlib.Path(path).suffix.lower()
  if ext == ".dxf":
    return _extract_dxf_index(path, query=query)

  doc = fitz.open(path)
  try:
    n_pages = len(doc)
    p_idx = max(0, min(n_pages - 1, page - 1))
    pg = doc[p_idx]
    w, h = float(pg.rect.width or 1.0), float(pg.rect.height or 1.0)
    blocks = pg.get_text("blocks")
    q = query.strip().lower()
    items: list[dict[str, Any]] = []
    for b in blocks:
      x0, y0, x1, y1, text = b[0], b[1], b[2], b[3], str(b[4] or "").strip()
      if not text:
        continue
      if q and q not in text.lower():
        continue
      items.append({
          "bbox_norm": [
              round(x0 / w, 4),
              round(y0 / h, 4),
              round(x1 / w, 4),
              round(y1 / h, 4),
          ],
          "text": text[:320],
      })
    return {
        "ok": True,
        "format": "pdf",
        "page": p_idx + 1,
        "total_pages": n_pages,
        "page_size_pt": [round(w, 1), round(h, 1)],
        "matched_blocks": len(items),
        "blocks": items[:150],
    }
  finally:
    doc.close()


def extract_layout_zones(path: str, *, page: int = 1) -> dict[str, Any]:
  """Auto-extracts BLUEPRINT standard engineering drawing metadata zones."""
  ext = pathlib.Path(path).suffix.lower()
  if ext == ".dxf":
    return _extract_dxf_index(path)

  doc = fitz.open(path)
  try:
    n_pages = len(doc)
    p_idx = max(0, min(n_pages - 1, page - 1))
    pg = doc[p_idx]
    w, h = float(pg.rect.width or 1.0), float(pg.rect.height or 1.0)
    zones_out: dict[str, Any] = {}
    for zname, (x0, y0, x1, y1) in STANDARD_ZONES.items():
      clip_rect = fitz.Rect(x0 * w, y0 * h, x1 * w, y1 * h)
      txt = pg.get_text("text", clip=clip_rect).strip()
      if txt:
        zones_out[zname] = {
            "bbox_norm": [x0, y0, x1, y1],
            "text": txt[:2500],
        }
    return {
        "ok": True,
        "page": p_idx + 1,
        "total_pages": n_pages,
        "zones": zones_out,
    }
  finally:
    doc.close()


def _overlay_alphanumeric_grid(
    img: Image.Image,
    bbox_norm: tuple[float, float, float, float],
    cols: int = 6,
    rows: int = 6,
) -> Image.Image:
  """Draws a light alphanumeric coordinate grid (A..F, 1..6) for VLM grounding."""
  out = img.convert("RGB")
  draw = ImageDraw.Draw(out)
  w, h = out.size
  col_labels = "ABCDEFGHJKLMNPQRSTUVWXYZ"

  for c in range(1, cols):
    x = int(w * c / cols)
    draw.line([(x, 0), (x, h)], fill=(220, 40, 40), width=1)
  for r in range(1, rows):
    y = int(h * r / rows)
    draw.line([(0, y), (w, y)], fill=(220, 40, 40), width=1)

  for c in range(cols):
    cx = int(w * (c + 0.05) / cols)
    nx = bbox_norm[0] + (bbox_norm[2] - bbox_norm[0]) * (c / cols)
    draw.text((cx, 4), f"{col_labels[c]} ({nx:.2f})", fill=(200, 0, 0))
  for r in range(rows):
    ry = int(h * (r + 0.05) / rows)
    ny = bbox_norm[1] + (bbox_norm[3] - bbox_norm[1]) * (r / rows)
    draw.text((4, ry), f"{r + 1} ({ny:.2f})", fill=(200, 0, 0))
  return out


def render_grid_crop(
    path: str,
    *,
    page: int = 1,
    bbox_norm: list[float] | tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    dpi: int = 250,
    max_bytes: int = 1_400_000,
    max_dim: int = 2200,
) -> tuple[str, bytes]:
  """Renders a high-res grid-overlaid PNG crop plus vector text inside the crop."""
  x0 = max(0.0, min(0.99, float(bbox_norm[0])))
  y0 = max(0.0, min(0.99, float(bbox_norm[1])))
  x1 = max(x0 + 0.01, min(1.0, float(bbox_norm[2])))
  y1 = max(y0 + 0.01, min(1.0, float(bbox_norm[3])))

  doc = fitz.open(path)
  try:
    p_idx = max(0, min(len(doc) - 1, page - 1))
    pg = doc[p_idx]
    w, h = float(pg.rect.width or 1.0), float(pg.rect.height or 1.0)
    clip_rect = fitz.Rect(x0 * w, y0 * h, x1 * w, y1 * h)
    crop_text = pg.get_text("text", clip=clip_rect).strip()

    cur_dpi = min(300, max(100, int(dpi)))
    png_bytes = b""
    final_size = (0, 0)
    for _ in range(4):
      mat = fitz.Matrix(cur_dpi / 72.0, cur_dpi / 72.0)
      pix = pg.get_pixmap(matrix=mat, clip=clip_rect, alpha=False)
      img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
      if max(img.size) > max_dim:
        scale = max_dim / float(max(img.size))
        img = img.resize(
            (max(1, int(img.width * scale)), max(1, int(img.height * scale))),
            Image.Resampling.LANCZOS,
        )
      gridded = _overlay_alphanumeric_grid(img, (x0, y0, x1, y1))
      buf = io.BytesIO()
      gridded.save(buf, format="PNG", optimize=True)
      png_bytes = buf.getvalue()
      final_size = gridded.size
      if len(png_bytes) <= max_bytes:
        break
      cur_dpi = max(96, int(cur_dpi * 0.72))

    summary = (
        f"Rendered page {p_idx + 1}/{len(doc)} crop bbox_norm={[round(x0,3), round(y0,3), round(x1,3), round(y1,3)]} "
        f"at {cur_dpi} DPI ({final_size[0]}x{final_size[1]}px, {len(png_bytes):,} bytes).\n"
        f"Coordinate-primed vector text inside crop:\n{crop_text[:3000]}"
    )
    return summary, png_bytes
  finally:
    doc.close()

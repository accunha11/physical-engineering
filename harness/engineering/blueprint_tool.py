"""Layout-aware blueprint retrieval and coordinate-primed coarse-to-fine cropping.

Implements Pillar 3 (adapted from BLUEPRINT, Feb 2026, and Coarse-to-Fine
Cropping, Aug 2026) inside `/opt/harness` across ALL drawing formats:
- Vector PDFs (`pymupdf`)
- CAD DXF drawings (`ezdxf`)
- Raster blueprint sheets (`.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`) and scanned
  PDFs via pre-bundled offline `RapidOCR` (`rapidocr-onnxruntime`), yielding
  normalized `[x0, y0, x1, y1]` coordinate priming even without vector text.

Three stages:
1. `extract_vector_index`: text + normalized `(x0, y0, x1, y1)` coordinates.
2. `extract_layout_zones`: automatic BLUEPRINT metadata zone extraction (Title
   Block, Revision Table, General Notes, Bottom Strip).
3. `render_grid_crop`: high-res (up to 300 DPI) true 24-bit RGB PNG crop with
   an overlaid alphanumeric reference grid (`A-F`, `1-6`) and strict byte caps.
"""

from __future__ import annotations

import gc
import io
import pathlib
from typing import Any

import ezdxf
import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw

RASTER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"})

# Standard engineering-sheet normalized metadata zones [x0, y0, x1, y1]
STANDARD_ZONES: dict[str, tuple[float, float, float, float]] = {
    "title_block": (0.72, 0.72, 1.0, 1.0),
    "revision_block": (0.72, 0.0, 1.0, 0.35),
    "general_notes_right": (0.68, 0.0, 1.0, 0.75),
    "general_notes_left": (0.0, 0.0, 0.32, 1.0),
    "bottom_strip": (0.0, 0.82, 1.0, 1.0),
}

_OCR_ENGINE: Any = None


def _get_ocr() -> Any:
  global _OCR_ENGINE
  if _OCR_ENGINE is None:
    from rapidocr_onnxruntime import RapidOCR
    _OCR_ENGINE = RapidOCR()
  return _OCR_ENGINE


def _ocr_pil_image(
    img: Image.Image,
    *,
    origin_norm: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    query: str = "",
    max_dim: int = 2400,
) -> list[dict[str, Any]]:
  """Runs offline RapidOCR on a PIL image and returns normalized bbox text items."""
  rgb = img.convert("RGB")
  w, h = rgb.size
  if max(w, h) > max_dim:
    scale = max_dim / float(max(w, h))
    rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
  rw, rh = rgb.size
  arr = np.asarray(rgb)
  ocr = _get_ocr()
  result, _ = ocr(arr)
  del arr
  if not result:
    return []

  ox0, oy0, ox1, oy1 = origin_norm
  ow, oh = ox1 - ox0, oy1 - oy0
  q = query.strip().lower()
  items: list[dict[str, Any]] = []
  for entry in result:
    box, text, score = entry[0], str(entry[1] or "").strip(), float(entry[2] or 0.0)
    if not text or score < 0.35:
      continue
    if q and q not in text.lower():
      continue
    xs = [pt[0] / float(rw) for pt in box]
    ys = [pt[1] / float(rh) for pt in box]
    bx0 = round(ox0 + min(xs) * ow, 4)
    by0 = round(oy0 + min(ys) * oh, 4)
    bx1 = round(ox0 + max(xs) * ow, 4)
    by1 = round(oy0 + max(ys) * oh, 4)
    items.append({
        "bbox_norm": [bx0, by0, bx1, by1],
        "text": text[:280],
        "conf": round(score, 2),
    })
  items.sort(key=lambda it: (round(it["bbox_norm"][1], 2), it["bbox_norm"][0]))
  return items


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


def _extract_raster_index(path: str, query: str = "") -> dict[str, Any]:
  with Image.open(path) as img:
    w, h = img.size
    items = _ocr_pil_image(img, query=query, max_dim=2600)
  gc.collect()
  return {
      "ok": True,
      "format": pathlib.Path(path).suffix.lower().lstrip("."),
      "image_size_px": [w, h],
      "extraction_method": "offline_rapidocr",
      "matched_blocks": len(items),
      "blocks": items[:220],
  }


def extract_vector_index(
    path: str, *, page: int = 1, query: str = ""
) -> dict[str, Any]:
  """Extracts text blocks with normalized `(x0, y0, x1, y1)` coordinates."""
  ext = pathlib.Path(path).suffix.lower()
  if ext == ".dxf":
    return _extract_dxf_index(path, query=query)
  if ext in RASTER_EXTS:
    return _extract_raster_index(path, query=query)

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
    method = "vector_pdf"
    if not items and not q:
      # Scanned raster PDF fallback -> offline RapidOCR!
      pix = pg.get_pixmap(matrix=fitz.Matrix(200 / 72.0, 200 / 72.0), alpha=False)
      img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
      items = _ocr_pil_image(img, query=query, max_dim=2400)
      method = "scanned_pdf_rapidocr"
    return {
        "ok": True,
        "format": "pdf",
        "extraction_method": method,
        "page": p_idx + 1,
        "total_pages": n_pages,
        "page_size_pt": [round(w, 1), round(h, 1)],
        "matched_blocks": len(items),
        "blocks": items[:180],
    }
  finally:
    doc.close()
    gc.collect()


def extract_layout_zones(path: str, *, page: int = 1) -> dict[str, Any]:
  """Auto-extracts BLUEPRINT standard engineering drawing metadata zones."""
  ext = pathlib.Path(path).suffix.lower()
  if ext == ".dxf":
    return _extract_dxf_index(path)
  if ext in RASTER_EXTS:
    zones_out: dict[str, Any] = {}
    with Image.open(path) as img:
      w, h = img.size
      for zname, (x0, y0, x1, y1) in STANDARD_ZONES.items():
        crop = img.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
        items = _ocr_pil_image(crop, origin_norm=(x0, y0, x1, y1), max_dim=1800)
        if items:
          zones_out[zname] = {
              "bbox_norm": [x0, y0, x1, y1],
              "text": "\n".join(it["text"] for it in items)[:2500],
          }
    gc.collect()
    return {
        "ok": True,
        "format": ext.lstrip("."),
        "image_size_px": [w, h],
        "zones": zones_out,
    }

  doc = fitz.open(path)
  try:
    n_pages = len(doc)
    p_idx = max(0, min(n_pages - 1, page - 1))
    pg = doc[p_idx]
    w, h = float(pg.rect.width or 1.0), float(pg.rect.height or 1.0)
    zones_out = {}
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
  """Draws a high-contrast RGB alphanumeric coordinate grid (A..F, 1..6) with white pill labels."""
  out = img.convert("RGB")
  draw = ImageDraw.Draw(out)
  w, h = out.size
  col_labels = "ABCDEFGHJKLMNPQRSTUVWXYZ"

  for c in range(1, cols):
    x = int(w * c / cols)
    draw.line([(x, 0), (x, h)], fill=(225, 70, 70), width=1)
  for r in range(1, rows):
    y = int(h * r / rows)
    draw.line([(0, y), (w, y)], fill=(225, 70, 70), width=1)

  for c in range(cols):
    cx = int(w * (c + 0.04) / cols)
    nx = bbox_norm[0] + (bbox_norm[2] - bbox_norm[0]) * (c / cols)
    lbl = f"{col_labels[c]}({nx:.2f})"
    draw.rectangle([cx - 2, 2, cx + len(lbl) * 6 + 4, 16], fill=(255, 255, 255), outline=(220, 60, 60))
    draw.text((cx, 3), lbl, fill=(185, 0, 0))
  for r in range(rows):
    ry = int(h * (r + 0.04) / rows)
    ny = bbox_norm[1] + (bbox_norm[3] - bbox_norm[1]) * (r / rows)
    lbl = f"{r + 1}({ny:.2f})"
    draw.rectangle([2, ry - 1, len(lbl) * 6 + 8, ry + 13], fill=(255, 255, 255), outline=(220, 60, 60))
    draw.text((4, ry), lbl, fill=(185, 0, 0))
  return out


def _encode_rgb_png(img: Image.Image, max_bytes: int) -> tuple[bytes, tuple[int, int]]:
  """Encodes a guaranteed true 24-bit RGB PNG (never grayscale) under max_bytes."""
  cur = img.convert("RGB")
  for _ in range(4):
    buf = io.BytesIO()
    # Do NOT pass optimize=True: Pillow can collapse monochrome blueprints to 1-channel
    # grayscale/palette PNG which Vertex AI multimodal endpoints reject with HTTP 400!
    cur.save(buf, format="PNG")
    data = buf.getvalue()
    if len(data) <= max_bytes or max(cur.size) <= 640:
      return data, cur.size
    cur = cur.resize(
        (max(1, int(cur.width * 0.75)), max(1, int(cur.height * 0.75))),
        Image.Resampling.LANCZOS,
    )
  return data, cur.size


def _layer_color(layer: str) -> tuple[int, int, int]:
  palette = [
      (25, 25, 25),
      (29, 78, 216),
      (185, 28, 28),
      (21, 128, 61),
      (126, 34, 206),
      (180, 83, 9),
      (15, 118, 110),
      (190, 24, 93),
  ]
  return palette[abs(hash(layer)) % len(palette)]


def _crop_dxf_region(
    path: str,
    bbox_norm: tuple[float, float, float, float],
    max_bytes: int = 1_400_000,
) -> tuple[str, bytes]:
  """Extracts DXF geometry/text/block/dimension entities in bbox_norm and renders a color-coded RGB wireframe PNG."""
  import math
  x0, y0, x1, y1 = bbox_norm
  doc = ezdxf.readfile(path)
  msp = doc.modelspace()

  xs: list[float] = []
  ys: list[float] = []
  segments: list[tuple[float, float, float, float, str]] = []
  circles: list[tuple[float, float, float, str]] = []
  texts: list[tuple[float, float, str, str, str]] = []  # (x, y, layer, etype, text)

  for ent in msp:
    layer = getattr(ent.dxf, "layer", "0")
    etype = ent.dxftype()
    if etype == "LINE":
      s, e = ent.dxf.start, ent.dxf.end
      xs.extend([float(s.x), float(e.x)])
      ys.extend([float(s.y), float(e.y)])
      segments.append((float(s.x), float(s.y), float(e.x), float(e.y), layer))
    elif etype == "LWPOLYLINE":
      pts = [(float(p[0]), float(p[1])) for p in ent.get_points()]
      for i in range(len(pts)):
        xs.append(pts[i][0])
        ys.append(pts[i][1])
        if i + 1 < len(pts):
          segments.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], layer))
      if getattr(ent, "closed", False) and len(pts) >= 2:
        segments.append((pts[-1][0], pts[-1][1], pts[0][0], pts[0][1], layer))
    elif etype == "POLYLINE":
      try:
        pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in ent.vertices]
        for i in range(len(pts)):
          xs.append(pts[i][0])
          ys.append(pts[i][1])
          if i + 1 < len(pts):
            segments.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], layer))
      except Exception:
        pass
    elif etype == "CIRCLE":
      c = ent.dxf.center
      r = abs(float(getattr(ent.dxf, "radius", 0.0)))
      cx, cy = float(c.x), float(c.y)
      xs.extend([cx - r, cx + r])
      ys.extend([cy - r, cy + r])
      circles.append((cx, cy, r, layer))
    elif etype == "ARC":
      c = ent.dxf.center
      r = abs(float(getattr(ent.dxf, "radius", 0.0)))
      a0 = math.radians(float(getattr(ent.dxf, "start_angle", 0.0)))
      a1 = math.radians(float(getattr(ent.dxf, "end_angle", 360.0)))
      if a1 <= a0:
        a1 += 2.0 * math.pi
      n_steps = 12
      prev = None
      for k in range(n_steps + 1):
        ang = a0 + (a1 - a0) * (k / n_steps)
        px_w, py_w = float(c.x) + r * math.cos(ang), float(c.y) + r * math.sin(ang)
        xs.append(px_w)
        ys.append(py_w)
        if prev is not None:
          segments.append((prev[0], prev[1], px_w, py_w, layer))
        prev = (px_w, py_w)
    elif etype in ("TEXT", "MTEXT", "ATTRIB"):
      txt = ent.plain_text() if etype == "MTEXT" else str(getattr(ent.dxf, "text", ""))
      ins = getattr(ent.dxf, "insert", None)
      if ins is not None and txt.strip():
        x, y = float(ins.x), float(ins.y)
        xs.append(x)
        ys.append(y)
        texts.append((x, y, layer, etype, txt.strip()[:240]))
    elif etype == "DIMENSION":
      txt = str(getattr(ent.dxf, "text", ""))
      dp = getattr(ent.dxf, "defpoint", None)
      if dp is not None:
        x, y = float(dp.x), float(dp.y)
        xs.append(x)
        ys.append(y)
        if txt.strip():
          texts.append((x, y, layer, "DIMENSION", txt.strip()[:160]))
    elif etype == "INSERT":
      ins = getattr(ent.dxf, "insert", None)
      bname = str(getattr(ent.dxf, "name", ""))
      if ins is not None:
        x, y = float(ins.x), float(ins.y)
        xs.append(x)
        ys.append(y)
        texts.append((x, y, layer, "INSERT", f"BLOCK:{bname}"))

  if not xs or not ys:
    blank = Image.new("RGB", (640, 480), (255, 255, 255))
    png_bytes, _ = _encode_rgb_png(blank, max_bytes)
    return "DXF modelspace contains no bounded geometric or text entities.", png_bytes

  min_x, max_x = min(xs), max(xs)
  min_y, max_y = min(ys), max(ys)
  span_x = max(1e-6, max_x - min_x)
  span_y = max(1e-6, max_y - min_y)

  # Map normalized screen-style bbox_norm (y=0 top -> max_y, y=1 bottom -> min_y)
  wx0 = min_x + x0 * span_x
  wx1 = min_x + x1 * span_x
  wy_top = max_y - y0 * span_y
  wy_bot = max_y - y1 * span_y
  pad_x, pad_y = span_x * 0.02, span_y * 0.02

  matched = [
      (x, y, layer, etype, txt)
      for (x, y, layer, etype, txt) in texts
      if (wx0 - pad_x <= x <= wx1 + pad_x) and (wy_bot - pad_y <= y <= wy_top + pad_y)
  ]
  matched.sort(key=lambda t: (-round(t[1], 2), t[0]))

  # Render crisp 24-bit color-coded RGB CAD preview: prefer ezdxf.addons.drawing (Matplotlib Agg)
  # for true hatches, dimensions, blocks & lineweights; fall back cleanly to our fast PIL wireframe!
  w_px, h_px = 1280, 960
  img = None
  render_engine = "pil_wireframe"
  try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from ezdxf.fonts import fonts as ezdxf_fonts

    # Register Matplotlib's bundled DejaVuSans TTF fonts so ezdxf renders crisp CAD TEXT/MTEXT in Debian Bookworm!
    mpl_ttf_dir = pathlib.Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    if mpl_ttf_dir.exists() and str(mpl_ttf_dir) not in (ezdxf.options.support_dirs or []):
      ezdxf.options.support_dirs.append(str(mpl_ttf_dir))
      ezdxf_fonts.build_system_font_cache()

    fig = plt.figure(figsize=(10.0, 7.5), dpi=128)
    ax = fig.add_axes([0.03, 0.04, 0.94, 0.93])
    ax.set_facecolor("white")
    fig.patch.set_facecolor("white")
    ctx = RenderContext(doc)
    out_backend = MatplotlibBackend(ax)
    Frontend(ctx, out_backend).draw_layout(msp, finalize=True)
    ax.set_xlim(wx0 - pad_x, wx1 + pad_x)
    ax.set_ylim(wy_bot - pad_y, wy_top + pad_y)
    ax.set_aspect("equal", adjustable="box")
    ax.axis("off")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=128, facecolor="white")
    plt.close(fig)
    buf.seek(0)
    img = Image.open(buf).convert("RGB")
    w_px, h_px = img.size
    draw = ImageDraw.Draw(img)
    render_engine = "ezdxf_matplotlib_hq"
  except Exception:
    img = None

  if img is None:
    img = Image.new("RGB", (w_px, h_px), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    cw = max(1e-6, wx1 - wx0)
    ch = max(1e-6, wy_top - wy_bot)
    scale = min((w_px - 80) / cw, (h_px - 80) / ch)
    off_x = (w_px - cw * scale) * 0.5
    off_y = (h_px - ch * scale) * 0.5

    def _to_px(x: float, y: float) -> tuple[int, int]:
      return int(off_x + (x - wx0) * scale), int(off_y + (wy_top - y) * scale)

    for sx, sy, ex, ey, layer in segments[:8000]:
      if max(sx, ex) < wx0 - pad_x or min(sx, ex) > wx1 + pad_x:
        continue
      if max(sy, ey) < wy_bot - pad_y or min(sy, ey) > wy_top + pad_y:
        continue
      draw.line([_to_px(sx, sy), _to_px(ex, ey)], fill=_layer_color(layer), width=2)

    for cx, cy, r, layer in circles[:2000]:
      if cx + r < wx0 - pad_x or cx - r > wx1 + pad_x or cy + r < wy_bot - pad_y or cy - r > wy_top + pad_y:
        continue
      p0 = _to_px(cx - r, cy + r)
      p1 = _to_px(cx + r, cy - r)
      draw.ellipse([min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])], outline=_layer_color(layer), width=2)

    for x, y, _, _, txt in matched[:140]:
      px, py = _to_px(x, y)
      draw.text((max(4, min(w_px - 50, px)), max(18, min(h_px - 18, py))), txt[:48], fill=(0, 60, 180))

  # World-unit coordinate legend strip along bottom edge
  draw.rectangle([0, h_px - 22, w_px, h_px], fill=(241, 245, 249))
  draw.text((8, h_px - 17), f"CAD World Window ({render_engine}): X=[{wx0:.2f}, {wx1:.2f}] | Y=[{wy_bot:.2f}, {wy_top:.2f}]", fill=(15, 23, 42))

  gridded = _overlay_alphanumeric_grid(img, (x0, y0, x1, y1))
  png_bytes, final_size = _encode_rgb_png(gridded, max_bytes)
  lines = [
      f"[{layer}|{etype} @ ({x:.2f},{y:.2f})] {txt}"
      for (x, y, layer, etype, txt) in matched[:140]
  ]
  summary = (
      f"Cropped DXF drawing ({render_engine}) bbox_norm={[round(x0,3), round(y0,3), round(x1,3), round(y1,3)]} "
      f"(world X=[{wx0:.2f},{wx1:.2f}], Y=[{wy_bot:.2f},{wy_top:.2f}]) -> "
      f"{final_size[0]}x{final_size[1]}px color-coded RGB render ({len(png_bytes):,} bytes).\n"
      f"Entities inside crop ({len(matched)} matched of {len(texts)} total text/block items):\n"
      + ("\n".join(lines)[:4500] if lines else "(no text/block entities inside this crop; try mode='index' or wider bbox_norm)")
  )
  gc.collect()
  return summary, png_bytes


def extract_auto_tiles(
    path: str,
    *,
    page: int = 1,
    cols: int = 2,
    rows: int = 2,
    overlap: float = 0.06,
    query: str = "",
) -> dict[str, Any]:
  """Splits dense PDF/PNG/DXF drawings into overlapping tiles with per-tile coordinate-primed OCR/text.

  Enables deterministic double-read visual grounding: the agent sees dense small-font
  callouts per quadrant along with exact `bbox_norm` coordinates to pass into
  `inspect_drawing(mode='crop')` for high-DPI visual double-checking.
  """
  cols = max(1, min(4, int(cols)))
  rows = max(1, min(4, int(rows)))
  ext = pathlib.Path(path).suffix.lower()
  tiles: list[dict[str, Any]] = []

  def _tile_bounds(c: int, r: int) -> tuple[float, float, float, float]:
    x0 = max(0.0, c / cols - (overlap if c > 0 else 0.0))
    y0 = max(0.0, r / rows - (overlap if r > 0 else 0.0))
    x1 = min(1.0, (c + 1) / cols + (overlap if c + 1 < cols else 0.0))
    y1 = min(1.0, (r + 1) / rows + (overlap if r + 1 < rows else 0.0))
    return (round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4))

  if ext in RASTER_EXTS:
    with Image.open(path) as img:
      w, h = img.size
      for r in range(rows):
        for c in range(cols):
          bn = _tile_bounds(c, r)
          crop = img.crop((int(bn[0] * w), int(bn[1] * h), int(bn[2] * w), int(bn[3] * h)))
          items = _ocr_pil_image(crop, origin_norm=bn, query=query, max_dim=1800)
          tiles.append({
              "tile": f"R{r+1}C{c+1}",
              "bbox_norm": list(bn),
              "item_count": len(items),
              "items": items[:40],
          })
    gc.collect()
    return {"ok": True, "format": ext.lstrip("."), "grid": [rows, cols], "tiles": tiles}

  if ext == ".dxf":
    idx = _extract_dxf_index(path, query=query)
    if not idx.get("ok") or not idx.get("text_bounds"):
      return {"ok": True, "format": "dxf", "grid": [rows, cols], "tiles": [], "index": idx}
    b = idx["text_bounds"]
    min_x, min_y = b["min_xy"]
    max_x, max_y = b["max_xy"]
    sx, sy = max(1e-6, max_x - min_x), max(1e-6, max_y - min_y)
    for r in range(rows):
      for c in range(cols):
        bn = _tile_bounds(c, r)
        wx0, wx1 = min_x + bn[0] * sx, min_x + bn[2] * sx
        wy_top, wy_bot = max_y - bn[1] * sy, max_y - bn[3] * sy
        matched = [
            it for it in idx["items"]
            if wx0 <= it["xy"][0] <= wx1 and wy_bot <= it["xy"][1] <= wy_top
        ]
        tiles.append({
            "tile": f"R{r+1}C{c+1}",
            "bbox_norm": list(bn),
            "item_count": len(matched),
            "items": matched[:40],
        })
    return {"ok": True, "format": "dxf", "grid": [rows, cols], "tiles": tiles}

  # PDF (vector or scanned)
  doc = fitz.open(path)
  try:
    p_idx = max(0, min(len(doc) - 1, page - 1))
    pg = doc[p_idx]
    w, h = float(pg.rect.width or 1.0), float(pg.rect.height or 1.0)
    q = query.strip().lower()
    for r in range(rows):
      for c in range(cols):
        bn = _tile_bounds(c, r)
        clip = fitz.Rect(bn[0] * w, bn[1] * h, bn[2] * w, bn[3] * h)
        blocks = pg.get_text("blocks", clip=clip)
        items = []
        for bl in blocks:
          txt = str(bl[4] or "").strip()
          if not txt or (q and q not in txt.lower()):
            continue
          items.append({
              "bbox_norm": [round(bl[0] / w, 4), round(bl[1] / h, 4), round(bl[2] / w, 4), round(bl[3] / h, 4)],
              "text": txt[:200],
          })
        if not items and not q:
          pix = pg.get_pixmap(matrix=fitz.Matrix(200 / 72.0, 200 / 72.0), clip=clip, alpha=False)
          im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
          items = _ocr_pil_image(im, origin_norm=bn, query=query, max_dim=1800)
        tiles.append({
            "tile": f"R{r+1}C{c+1}",
            "bbox_norm": list(bn),
            "item_count": len(items),
            "items": items[:40],
        })
    return {"ok": True, "format": "pdf", "page": p_idx + 1, "total_pages": len(doc), "grid": [rows, cols], "tiles": tiles}
  finally:
    doc.close()
    gc.collect()


def render_grid_crop(
    path: str,
    *,
    page: int = 1,
    bbox_norm: list[float] | tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    dpi: int = 250,
    max_bytes: int = 1_400_000,
    max_dim: int = 2200,
) -> tuple[str, bytes]:
  """Renders a high-res RGB grid-overlaid PNG crop plus text/OCR inside the crop."""
  x0 = max(0.0, min(0.99, float(bbox_norm[0])))
  y0 = max(0.0, min(0.99, float(bbox_norm[1])))
  x1 = max(x0 + 0.01, min(1.0, float(bbox_norm[2])))
  y1 = max(y0 + 0.01, min(1.0, float(bbox_norm[3])))

  ext = pathlib.Path(path).suffix.lower()
  if ext == ".dxf":
    return _crop_dxf_region(path, (x0, y0, x1, y1), max_bytes=max_bytes)
  if ext in RASTER_EXTS:
    with Image.open(path) as src:
      w, h = src.size
      crop = src.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h))).convert("RGB")
    ocr_items = _ocr_pil_image(crop, origin_norm=(x0, y0, x1, y1), max_dim=2200)
    if max(crop.size) > max_dim:
      scale = max_dim / float(max(crop.size))
      crop = crop.resize((max(1, int(crop.width * scale)), max(1, int(crop.height * scale))), Image.Resampling.LANCZOS)
    gridded = _overlay_alphanumeric_grid(crop, (x0, y0, x1, y1))
    png_bytes, final_size = _encode_rgb_png(gridded, max_bytes)
    ocr_lines = "\n".join(
        f"[{it['bbox_norm'][0]:.3f},{it['bbox_norm'][1]:.3f}] {it['text']}"
        for it in ocr_items[:120]
    )
    summary = (
        f"Cropped raster drawing ({w}x{h}px) bbox_norm={[round(x0,3), round(y0,3), round(x1,3), round(y1,3)]} "
        f"-> {final_size[0]}x{final_size[1]}px RGB PNG ({len(png_bytes):,} bytes).\n"
        f"Coordinate-primed OCR text inside crop ({len(ocr_items)} items):\n{ocr_lines[:4500]}"
    )
    gc.collect()
    return summary, png_bytes

  doc = fitz.open(path)
  try:
    p_idx = max(0, min(len(doc) - 1, page - 1))
    pg = doc[p_idx]
    w, h = float(pg.rect.width or 1.0), float(pg.rect.height or 1.0)
    clip_rect = fitz.Rect(x0 * w, y0 * h, x1 * w, y1 * h)
    crop_text = pg.get_text("text", clip=clip_rect).strip()

    cur_dpi = min(300, max(100, int(dpi)))
    mat = fitz.Matrix(cur_dpi / 72.0, cur_dpi / 72.0)
    pix = pg.get_pixmap(matrix=mat, clip=clip_rect, alpha=False)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    if not crop_text:
      ocr_items = _ocr_pil_image(img, origin_norm=(x0, y0, x1, y1), max_dim=2000)
      crop_text = "\n".join(f"[{it['bbox_norm'][0]:.3f},{it['bbox_norm'][1]:.3f}] {it['text']}" for it in ocr_items[:100])
    if max(img.size) > max_dim:
      scale = max_dim / float(max(img.size))
      img = img.resize(
          (max(1, int(img.width * scale)), max(1, int(img.height * scale))),
          Image.Resampling.LANCZOS,
      )
    gridded = _overlay_alphanumeric_grid(img, (x0, y0, x1, y1))
    png_bytes, final_size = _encode_rgb_png(gridded, max_bytes)
    summary = (
        f"Rendered page {p_idx + 1}/{len(doc)} crop bbox_norm={[round(x0,3), round(y0,3), round(x1,3), round(y1,3)]} "
        f"at {cur_dpi} DPI ({final_size[0]}x{final_size[1]}px RGB PNG, {len(png_bytes):,} bytes).\n"
        f"Coordinate-primed text inside crop:\n{crop_text[:4000]}"
    )
    return summary, png_bytes
  finally:
    doc.close()
    gc.collect()

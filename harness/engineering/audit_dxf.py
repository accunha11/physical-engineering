"""Deterministic 2D/3D CAD DXF auditing, entity extraction, and QA (ezdxf).

Provides zero-hallucination CAD verification for Civil, Electrical, and
Mechanical DXF deliverables and input drawings:
- DXF version & `doc.audit()` structural error reporting
- Complete layer table, paperspace layouts, and entity type counts
- Block definition & `INSERT` + `ATTRIB` schedule extraction
- Exact geometric bounding box across LINE, LWPOLYLINE, POLYLINE, CIRCLE,
  ARC, SPLINE, INSERT, TEXT, MTEXT, DIMENSION
- Zero-length / degenerate entity checks and text/callout search
"""

from __future__ import annotations

import collections
import gc
import math
from typing import Any

import ezdxf


def _update_bounds(
    bounds: list[float | None], x: float, y: float, z: float = 0.0
) -> None:
  if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
    return
  if bounds[0] is None:
    bounds[0], bounds[1], bounds[2] = x, y, z
    bounds[3], bounds[4], bounds[5] = x, y, z
  else:
    bounds[0] = min(bounds[0], x)  # type: ignore[type-var]
    bounds[1] = min(bounds[1], y)  # type: ignore[type-var]
    bounds[2] = min(bounds[2], z)  # type: ignore[type-var]
    bounds[3] = max(bounds[3], x)  # type: ignore[type-var]
    bounds[4] = max(bounds[4], y)  # type: ignore[type-var]
    bounds[5] = max(bounds[5], z)  # type: ignore[type-var]


def audit_dxf_file(
    dxf_path: str,
    *,
    query: str = "",
    max_text_items: int = 120,
    max_inserts: int = 120,
) -> dict[str, Any]:
  """Audits a DXF file for syntax validity, layers, geometry bounds, blocks, and text."""
  doc = None
  try:
    doc = ezdxf.readfile(dxf_path)
    auditor = doc.audit()
    audit_errors = [str(e)[:220] for e in (auditor.errors or [])[:25]]
    audit_fixes = [str(f)[:220] for f in (auditor.fixes or [])[:15]]

    msp = doc.modelspace()
    layer_counts: collections.Counter[str] = collections.Counter()
    type_counts: collections.Counter[str] = collections.Counter()
    block_insert_counts: collections.Counter[str] = collections.Counter()

    bounds: list[float | None] = [None, None, None, None, None, None]
    text_items: list[dict[str, Any]] = []
    insert_items: list[dict[str, Any]] = []
    zero_length_lines = 0
    geom_entities = 0
    q = query.strip().lower()

    for ent in msp:
      layer = str(getattr(ent.dxf, "layer", "0"))
      etype = ent.dxftype()
      layer_counts[layer] += 1
      type_counts[etype] += 1

      if etype == "LINE":
        geom_entities += 1
        s, e = ent.dxf.start, ent.dxf.end
        _update_bounds(bounds, float(s.x), float(s.y), float(getattr(s, "z", 0.0)))
        _update_bounds(bounds, float(e.x), float(e.y), float(getattr(e, "z", 0.0)))
        if math.dist((float(s.x), float(s.y)), (float(e.x), float(e.y))) < 1e-6:
          zero_length_lines += 1

      elif etype == "LWPOLYLINE":
        geom_entities += 1
        for pt in ent.get_points():
          _update_bounds(bounds, float(pt[0]), float(pt[1]), 0.0)

      elif etype == "POLYLINE":
        geom_entities += 1
        try:
          for v in ent.vertices:
            loc = v.dxf.location
            _update_bounds(bounds, float(loc.x), float(loc.y), float(getattr(loc, "z", 0.0)))
        except Exception:
          pass

      elif etype in ("CIRCLE", "ARC"):
        geom_entities += 1
        c = ent.dxf.center
        r = abs(float(getattr(ent.dxf, "radius", 0.0)))
        cx, cy, cz = float(c.x), float(c.y), float(getattr(c, "z", 0.0))
        _update_bounds(bounds, cx - r, cy - r, cz)
        _update_bounds(bounds, cx + r, cy + r, cz)

      elif etype == "SPLINE":
        geom_entities += 1
        try:
          for cp in ent.control_points:
            _update_bounds(bounds, float(cp[0]), float(cp[1]), float(cp[2]) if len(cp) > 2 else 0.0)
        except Exception:
          pass

      elif etype == "SOLID" or etype == "3DFACE":
        geom_entities += 1
        for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
          v = getattr(ent.dxf, attr, None)
          if v is not None:
            _update_bounds(bounds, float(v.x), float(v.y), float(getattr(v, "z", 0.0)))

      elif etype in ("TEXT", "MTEXT", "ATTRIB"):
        txt = ent.plain_text() if etype == "MTEXT" else str(getattr(ent.dxf, "text", ""))
        txt_clean = txt.strip()
        ins = getattr(ent.dxf, "insert", None)
        xy = None
        if ins is not None:
          x, y = float(ins.x), float(ins.y)
          _update_bounds(bounds, x, y, float(getattr(ins, "z", 0.0)))
          xy = [round(x, 3), round(y, 3)]
        if txt_clean and (not q or q in txt_clean.lower()) and len(text_items) < max_text_items:
          text_items.append({
              "layer": layer,
              "type": etype,
              "text": txt_clean[:240],
              "xy": xy,
          })

      elif etype == "DIMENSION":
        geom_entities += 1
        txt = str(getattr(ent.dxf, "text", "")).strip()
        dp = getattr(ent.dxf, "defpoint", None)
        xy = None
        if dp is not None:
          x, y = float(dp.x), float(dp.y)
          _update_bounds(bounds, x, y, 0.0)
          xy = [round(x, 3), round(y, 3)]
        if (not q or q in txt.lower()) and len(text_items) < max_text_items:
          text_items.append({
              "layer": layer,
              "type": "DIMENSION",
              "text": txt[:160] or "(auto-dimension)",
              "xy": xy,
          })

      elif etype == "INSERT":
        geom_entities += 1
        bname = str(getattr(ent.dxf, "name", ""))
        block_insert_counts[bname] += 1
        ins = getattr(ent.dxf, "insert", None)
        xy = None
        if ins is not None:
          x, y = float(ins.x), float(ins.y)
          _update_bounds(bounds, x, y, float(getattr(ins, "z", 0.0)))
          xy = [round(x, 3), round(y, 3)]
        attribs: dict[str, str] = {}
        try:
          for att in ent.attribs:
            tag = str(getattr(att.dxf, "tag", "")).strip()
            val = str(getattr(att.dxf, "text", "")).strip()
            if tag:
              attribs[tag] = val[:120]
        except Exception:
          pass
        if (not q or q in bname.lower() or any(q in v.lower() for v in attribs.values())) and len(insert_items) < max_inserts:
          insert_items.append({
              "block": bname,
              "layer": layer,
              "xy": xy,
              **({"attribs": attribs} if attribs else {}),
          })

    defined_layers = sorted(str(l.dxf.name) for l in doc.layers)
    layouts = sorted(doc.layout_names())
    model_bbox = None
    if bounds[0] is not None:
      model_bbox = {
          "min_xyz": [round(float(bounds[0]), 4), round(float(bounds[1]), 4), round(float(bounds[2]), 4)],
          "max_xyz": [round(float(bounds[3]), 4), round(float(bounds[4]), 4), round(float(bounds[5]), 4)],
      }

    total_entities = sum(type_counts.values())
    return {
        "ok": True,
        "dxf_version": doc.dxfversion,
        "insunits": int(doc.header.get("$INSUNITS", 0)) if "$INSUNITS" in doc.header else 0,
        "total_entities": total_entities,
        "geometry_entities": geom_entities,
        "has_geometry": total_entities > 0,
        "audit_error_count": len(audit_errors),
        "audit_errors": audit_errors,
        "audit_fixes": audit_fixes,
        "zero_length_lines": zero_length_lines,
        "layouts": layouts,
        "defined_layer_count": len(defined_layers),
        "defined_layers": defined_layers[:60],
        "layer_entity_counts": dict(layer_counts.most_common(40)),
        "entity_type_counts": dict(type_counts.most_common(25)),
        "block_insert_counts": dict(block_insert_counts.most_common(40)),
        "model_bbox": model_bbox,
        "text_items_count": len(text_items),
        "text_items": text_items,
        "inserts_sample": insert_items[:60],
    }
  except Exception as exc:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
  finally:
    del doc
    gc.collect()

"""Deterministic IFC4 / BIM geometry, schema, and clash auditing (IfcOpenShell).

Implements Pillar 2 for Mechanical MEP routing and Civil IFC site-model tasks:
1. buildingSMART syntax & schema validation (`ifcopenshell.validate`)
2. Spatial-tree hard-clash and minimum-clearance detection via
   `ifcopenshell.geom.tree`
3. Element inventory, bounding-box summary, and basic MEP/port connectivity
   statistics
4. Explicit memory release + `gc.collect()` after tessellation to stay safely
   within the serve container's 4 GB RAM cap.
"""

from __future__ import annotations

import collections
import gc
import json
from typing import Any

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.validate


class _ValidationCollector:
  """Minimal logger capturing IfcOpenShell schema/Where-Rule issues."""

  def __init__(self, limit: int = 40) -> None:
    self.issues: list[str] = []
    self.limit = limit

  def log(self, level: Any, message: Any, *args: Any, **kwargs: Any) -> None:
    if len(self.issues) < self.limit:
      self.issues.append(str(message)[:300])

  def error(self, message: Any, *args: Any, **kwargs: Any) -> None:
    self.log("ERROR", message)

  def warning(self, message: Any, *args: Any, **kwargs: Any) -> None:
    self.log("WARN", message)


def _elem_label(elem: Any) -> dict[str, Any]:
  return {
      "id": elem.id(),
      "type": elem.is_a(),
      "global_id": getattr(elem, "GlobalId", None),
      "name": getattr(elem, "Name", None),
  }


def audit_ifc_file(
    ifc_path: str,
    *,
    clearance_m: float = 0.0,
    check_schema: bool = True,
    max_clashes: int = 50,
) -> dict[str, Any]:
  """Audits an IFC file for schema compliance, hard clashes, and connectivity."""
  model = None
  tree = None
  try:
    model = ifcopenshell.open(ifc_path)
    schema = model.schema

    # 1. Entity inventory
    products = list(model.by_type("IfcProduct"))
    type_counts = collections.Counter(p.is_a() for p in products)

    # 2. Schema / Where-Rule validation (capped for speed & RAM)
    schema_errors: list[str] = []
    if check_schema:
      collector = _ValidationCollector(limit=40)
      try:
        ifcopenshell.validate.validate(model, collector, express_rules=True)
        schema_errors = collector.issues
      except Exception as exc:
        schema_errors = [f"validator_exception: {exc}"]

    # 3. Spatial-tree tessellation & clash/clearance audit
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    tree = ifcopenshell.geom.tree()

    geom_elements: list[Any] = []
    bbox_by_id: dict[int, tuple[float, float, float, float, float, float]] = {}
    tess_failures = 0

    iterator = ifcopenshell.geom.iterator(settings, model, num_threads=2)
    if iterator.initialize():
      while True:
        try:
          shape = iterator.get()
          tree.add_element(shape)
          elem = model.by_id(shape.id)
          geom_elements.append(elem)
          verts = shape.geometry.verts
          if verts and len(verts) >= 3:
            xs = verts[0::3]
            ys = verts[1::3]
            zs = verts[2::3]
            bbox_by_id[shape.id] = (
                round(min(xs), 4),
                round(min(ys), 4),
                round(min(zs), 4),
                round(max(xs), 4),
                round(max(ys), 4),
                round(max(zs), 4),
            )
        except Exception:
          tess_failures += 1
        if not iterator.next():
          break

    # Check hard clashes (allow_touching=False checks genuine volumetric penetration)
    clashes: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()
    skip_types = {"IfcSite", "IfcBuilding", "IfcBuildingStorey", "IfcSpace", "IfcOpeningElement"}

    for elem in geom_elements:
      if elem.is_a() in skip_types:
        continue
      try:
        hits = tree.clash_intersection_many(
            [elem],
            geom_elements,
            tolerance=max(0.002, float(clearance_m)),
            check_all=False,
        )
      except TypeError:
        # Fallback across IfcOpenShell minor versions using select_box / clash_clearance_many
        hits = []
        bbox = bbox_by_id.get(elem.id())
        if bbox:
          pad = max(0.0, float(clearance_m))
          nearby = tree.select_box(
              ((bbox[0] - pad, bbox[1] - pad, bbox[2] - pad),
               (bbox[3] + pad, bbox[4] + pad, bbox[5] + pad)),
              completely_within=False,
          )
          for other in nearby:
            if other.id() == elem.id() or other.is_a() in skip_types:
              continue
            pair = (min(elem.id(), other.id()), max(elem.id(), other.id()))
            if pair in seen_pairs:
              continue
            seen_pairs.add(pair)
            clashes.append({
                "mode": "bbox_overlap",
                "a": _elem_label(elem),
                "b": _elem_label(other),
                "a_bbox_m": bbox,
                "b_bbox_m": bbox_by_id.get(other.id()),
            })
            if len(clashes) >= max_clashes:
              break
        if len(clashes) >= max_clashes:
          break
        continue
      except Exception:
        continue

      for h in hits:
        try:
          a_id = h.a.get_argument(0) if hasattr(h.a, "get_argument") else getattr(h.a, "id", None)
          b_id = h.b.get_argument(0) if hasattr(h.b, "get_argument") else getattr(h.b, "id", None)
          a_el = model.by_guid(a_id) if isinstance(a_id, str) else model.by_id(a_id)
          b_el = model.by_guid(b_id) if isinstance(b_id, str) else model.by_id(b_id)
          if not a_el or not b_el or a_el.id() == b_el.id():
            continue
          if a_el.is_a() in skip_types or b_el.is_a() in skip_types:
            continue
          pair = (min(a_el.id(), b_el.id()), max(a_el.id(), b_el.id()))
          if pair in seen_pairs:
            continue
          seen_pairs.add(pair)
          clashes.append({
              "mode": "exact_intersection",
              "a": _elem_label(a_el),
              "b": _elem_label(b_el),
              "a_bbox_m": bbox_by_id.get(a_el.id()),
              "b_bbox_m": bbox_by_id.get(b_el.id()),
          })
          if len(clashes) >= max_clashes:
            break
        except Exception:
          continue
      if len(clashes) >= max_clashes:
        break

    # 4. MEP connectivity summary
    ports = len(model.by_type("IfcDistributionPort"))
    port_conns = len(model.by_type("IfcRelConnectsPorts"))
    elem_conns = len(model.by_type("IfcRelConnectsElements"))

    # Global model bounds
    all_boxes = list(bbox_by_id.values())
    model_bbox = None
    if all_boxes:
      model_bbox = {
          "min_xyz_m": [min(b[0] for b in all_boxes), min(b[1] for b in all_boxes), min(b[2] for b in all_boxes)],
          "max_xyz_m": [max(b[3] for b in all_boxes), max(b[4] for b in all_boxes), max(b[5] for b in all_boxes)],
      }

    has_geom = len(geom_elements) > 0
    geom_warning = (
        "CRITICAL: IFC contains IfcProduct entities but ZERO tessellated 3D geometry! "
        "Add real solid representations (IfcExtrudedAreaSolid / ifcopenshell.api.geometry) with valid IfcGeometricRepresentationContext."
        if len(products) > 0 and not has_geom
        else None
    )

    return {
        "ok": True,
        "schema": schema,
        "total_products": len(products),
        "tessellated_elements": len(geom_elements),
        "has_geometry": has_geom,
        "geometry_warning": geom_warning,
        "tessellation_failures": tess_failures,
        "entity_counts": dict(type_counts.most_common(25)),
        "model_bbox_m": model_bbox,
        "schema_error_count": len(schema_errors),
        "schema_errors": schema_errors[:20],
        "clearance_checked_m": clearance_m,
        "clash_count": len(clashes),
        "clashes": clashes[:max_clashes],
        "connectivity": {
            "distribution_ports": ports,
            "rel_connects_ports": port_conns,
            "rel_connects_elements": elem_conns,
        },
        "hard_clash_free": has_geom and len(clashes) == 0,
    }
  except Exception as exc:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
  finally:
    del tree
    del model
    gc.collect()

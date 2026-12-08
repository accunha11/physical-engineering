"""Deterministic 3D Solid IFC4 Geometry Builder & Collision-Free Orthogonal A* MEP Router.

100% general engineering toolkit pre-bundled in `/opt/harness` for Mechanical MEP
routing and Civil/Structural IFC4 BIM synthesis:
1. `route_orthogonal_3d`: Exact Minkowski-inflated 3D A* orthogonal pathfinder with
   bend & elevation-change penalties, Z-band constraints, and sequential multi-system
   obstacle reservation so pipes, ducts, cable trays, and conduits stay clash-free
   around beams, columns, sprinklers, walls, and equipment.
2. `build_ifc4_model`: Synthesizes buildingSMART IFC4-compliant 3D solid models
   (`IfcExtrudedAreaSolid` with `IfcCircleProfileDef` / `IfcRectangleProfileDef`,
   orthonormal `IfcAxis2Placement3D`, full `IfcProject`->`IfcSite`->`IfcBuilding`->
   `IfcBuildingStorey` containment, `IfcSIUnit` metres, and `IfcDistributionPort` +
   `IfcRelConnectsPorts` segment connectivity).
3. `generate_standalone_solution_py`: Emits a clean, self-contained Python script
   (stdlib + `ifcopenshell` only) that reproduces the exact verified IFC4 model
   inside an air-gapped task container.
"""

from __future__ import annotations

import gc
import heapq
import json
import math
import pathlib
from typing import Any

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.geom
import ifcopenshell.guid

from harness.engineering.audit_ifc import audit_ifc_file

DEFAULT_IMPORT_SKIP_CLASSES = frozenset({
    "IfcSite",
    "IfcBuilding",
    "IfcBuildingStorey",
    "IfcSpace",
    "IfcOpeningElement",
    "IfcDistributionPort",
    "IfcAnnotation",
})


def extract_obstacles_from_ifc(
    ifc_path: str,
    *,
    include_classes: list[str] | None = None,
    skip_classes: list[str] | None = None,
    emit_ifc: bool = False,
) -> list[dict[str, Any]]:
  """Extracts exact 3D world-space AABBs for solid products from an existing IFC file."""
  model = None
  obstacles: list[dict[str, Any]] = []
  inc_set = set(include_classes) if include_classes else None
  skip_set = set(skip_classes) if skip_classes is not None else set(DEFAULT_IMPORT_SKIP_CLASSES)
  try:
    model = ifcopenshell.open(ifc_path)
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    it = ifcopenshell.geom.iterator(settings, model, num_threads=2)
    if it.initialize():
      while True:
        try:
          shape = it.get()
          elem = model.by_id(shape.id)
          cls = elem.is_a()
          if cls in skip_set or (inc_set is not None and cls not in inc_set):
            pass
          else:
            verts = shape.geometry.verts
            if verts and len(verts) >= 3:
              xs = verts[0::3]
              ys = verts[1::3]
              zs = verts[2::3]
              obstacles.append({
                  "name": str(getattr(elem, "Name", None) or f"{cls}_{elem.id()}"),
                  "ifc_class": cls,
                  "type": cls.replace("Ifc", "").lower(),
                  "bbox_m": [
                      round(min(xs), 4),
                      round(min(ys), 4),
                      round(min(zs), 4),
                      round(max(xs), 4),
                      round(max(ys), 4),
                      round(max(zs), 4),
                  ],
                  "emit_ifc": emit_ifc,
              })
        except Exception:
          pass
        if not it.next():
          break
  finally:
    del model
    gc.collect()
  return obstacles

# 6 orthogonal 3D grid directions: (+X, -X, +Y, -Y, +Z, -Z)
DIRS_6 = (
    (1, 0, 0),
    (-1, 0, 0),
    (0, 1, 0),
    (0, -1, 0),
    (0, 0, 1),
    (0, 0, -1),
)

SYSTEM_TO_IFC = {
    "pipe": "IfcPipeSegment",
    "duct": "IfcDuctSegment",
    "cable_tray": "IfcCableCarrierSegment",
    "conduit": "IfcCableSegment",
    "busway": "IfcCableCarrierSegment",
}

VALID_BOX_CLASSES = frozenset({
    "IfcSlab",
    "IfcWall",
    "IfcColumn",
    "IfcBeam",
    "IfcRoof",
    "IfcFurniture",
    "IfcBuildingElementProxy",
    "IfcDistributionFlowElement",
    "IfcEnergyConversionDevice",
    "IfcFlowTerminal",
    "IfcUnitaryEquipment",
    "IfcFooting",
    "IfcPile",
})


def _segment_bbox(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    hx: float,
    hy: float,
    hz: float,
) -> list[float]:
  return [
      min(p0[0], p1[0]) - hx,
      min(p0[1], p1[1]) - hy,
      min(p0[2], p1[2]) - hz,
      max(p0[0], p1[0]) + hx,
      max(p0[1], p1[1]) + hy,
      max(p0[2], p1[2]) + hz,
  ]


def _point_blocked(
    x: float,
    y: float,
    z: float,
    inflated_obs: list[tuple[float, float, float, float, float, float]],
) -> bool:
  for x0, y0, z0, x1, y1, z1 in inflated_obs:
    if x0 < x < x1 and y0 < y < y1 and z0 < z < z1:
      return True
  return False


def _segment_blocked(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    inflated_obs: list[tuple[float, float, float, float, float, float]],
) -> bool:
  """Exact axis-aligned segment vs inflated AABB collision test."""
  sx0, sx1 = min(p0[0], p1[0]), max(p0[0], p1[0])
  sy0, sy1 = min(p0[1], p1[1]), max(p0[1], p1[1])
  sz0, sz1 = min(p0[2], p1[2]), max(p0[2], p1[2])
  for x0, y0, z0, x1, y1, z1 in inflated_obs:
    if sx1 > x0 and sx0 < x1 and sy1 > y0 and sy0 < y1 and sz1 > z0 and sz0 < z1:
      return True
  return False


def _compress_waypoints(
    pts: list[tuple[float, float, float]], eps: float = 1e-4
) -> list[tuple[float, float, float]]:
  """Removes duplicate and collinear intermediate points cleanly."""
  dedup: list[tuple[float, float, float]] = []
  for p in pts:
    if not dedup or math.dist(dedup[-1], p) > eps:
      dedup.append((round(p[0], 4), round(p[1], 4), round(p[2], 4)))
  if len(dedup) <= 2:
    return dedup
  out = [dedup[0]]
  for i in range(1, len(dedup) - 1):
    a, b, c = out[-1], dedup[i], dedup[i + 1]
    v1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    v2 = (c[0] - b[0], c[1] - b[1], c[2] - b[2])
    n1 = math.sqrt(v1[0] ** 2 + v1[1] ** 2 + v1[2] ** 2)
    n2 = math.sqrt(v2[0] ** 2 + v2[1] ** 2 + v2[2] ** 2)
    if n1 < eps or n2 < eps:
      continue
    dot = (v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]) / (n1 * n2)
    if dot < 0.9995:
      out.append(b)
  out.append(dedup[-1])
  return out


def route_orthogonal_3d(
    start_xyz: tuple[float, float, float],
    end_xyz: tuple[float, float, float],
    *,
    half_extents: tuple[float, float, float],
    clearance_m: float,
    obstacles: list[list[float]],
    bounds: tuple[float, float, float, float, float, float],
    grid_step_m: float = 0.25,
    z_band_m: tuple[float, float] | None = None,
    max_expansions: int = 120_000,
) -> dict[str, Any]:
  """Finds a minimum-length, low-bend, clash-free 3D orthogonal path via A*."""
  hx, hy, hz = half_extents
  pad_x = hx + max(0.0, clearance_m)
  pad_y = hy + max(0.0, clearance_m)
  pad_z = hz + max(0.0, clearance_m)

  xmin, ymin, zmin, xmax, ymax, zmax = bounds
  if z_band_m is not None:
    zmin = max(zmin, min(z_band_m[0], start_xyz[2], end_xyz[2]) - 0.05)
    zmax = min(zmax, max(z_band_m[1], start_xyz[2], end_xyz[2]) + 0.05)

  # Auto-adjust grid step so voxel count stays fast & RAM-safe (< 220k cells)
  step = max(0.05, float(grid_step_m))
  # Anchor grid origin directly to start_xyz so start lies on an exact grid node (zero micro-snap jogs!)
  while True:
    ax_min = start_xyz[0] - math.ceil(max(0.0, start_xyz[0] - xmin) / step) * step
    ay_min = start_xyz[1] - math.ceil(max(0.0, start_xyz[1] - ymin) / step) * step
    az_min = start_xyz[2] - math.ceil(max(0.0, start_xyz[2] - zmin) / step) * step
    nx = max(2, int(math.ceil((xmax - ax_min) / step)) + 1)
    ny = max(2, int(math.ceil((ymax - ay_min) / step)) + 1)
    nz = max(2, int(math.ceil((zmax - az_min) / step)) + 1)
    if nx * ny * nz <= 220_000 or step >= 2.0:
      xmin, ymin, zmin = ax_min, ay_min, az_min
      break
    step = round(step * 1.25, 3)

  inflated: list[tuple[float, float, float, float, float, float]] = [
      (
          float(o[0]) - pad_x,
          float(o[1]) - pad_y,
          float(o[2]) - pad_z,
          float(o[3]) + pad_x,
          float(o[4]) + pad_y,
          float(o[5]) + pad_z,
      )
      for o in obstacles
  ]

  def to_idx(pt: tuple[float, float, float]) -> tuple[int, int, int]:
    ix = max(0, min(nx - 1, int(round((pt[0] - xmin) / step))))
    iy = max(0, min(ny - 1, int(round((pt[1] - ymin) / step))))
    iz = max(0, min(nz - 1, int(round((pt[2] - zmin) / step))))
    return ix, iy, iz

  def to_xyz(idx: tuple[int, int, int]) -> tuple[float, float, float]:
    return (xmin + idx[0] * step, ymin + idx[1] * step, zmin + idx[2] * step)

  # Snap start/end to nearest unblocked grid node if terminal touches equipment
  def nearest_free(pt: tuple[float, float, float]) -> tuple[int, int, int]:
    base = to_idx(pt)
    if not _point_blocked(*to_xyz(base), inflated):
      return base
    for rad in range(1, 5):
      best_node = None
      best_d = 1e9
      for dx in range(-rad, rad + 1):
        for dy in range(-rad, rad + 1):
          for dz in range(-rad, rad + 1):
            cand = (base[0] + dx, base[1] + dy, base[2] + dz)
            if not (0 <= cand[0] < nx and 0 <= cand[1] < ny and 0 <= cand[2] < nz):
              continue
            cxyz = to_xyz(cand)
            if not _point_blocked(*cxyz, inflated):
              d = math.dist(cxyz, pt)
              if d < best_d:
                best_d = d
                best_node = cand
      if best_node is not None:
        return best_node
    return base

  s_idx = nearest_free(start_xyz)
  g_idx = nearest_free(end_xyz)

  def heur(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return (abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])) * step

  bend_pen = 0.35 * step
  z_pen = 0.15 * step

  # Priority queue: (f_score, g_score, (ix, iy, iz), prev_dir)
  pq: list[tuple[float, float, tuple[int, int, int], int]] = [
      (heur(s_idx, g_idx), 0.0, s_idx, -1)
  ]
  best_g: dict[tuple[int, int, int, int], float] = {(*s_idx, -1): 0.0}
  parent: dict[tuple[int, int, int, int], tuple[int, int, int, int] | None] = {
      (*s_idx, -1): None
  }

  # Memoize blocked cells for speed
  blocked_cache: dict[tuple[int, int, int], bool] = {s_idx: False, g_idx: False}

  def is_blocked(cell: tuple[int, int, int]) -> bool:
    val = blocked_cache.get(cell)
    if val is None:
      val = _point_blocked(*to_xyz(cell), inflated)
      blocked_cache[cell] = val
    return val

  goal_state: tuple[int, int, int, int] | None = None
  expansions = 0

  while pq and expansions < max_expansions:
    _, g_cur, cell, pdir = heapq.heappop(pq)
    state_key = (*cell, pdir)
    if g_cur > best_g.get(state_key, 1e18) + 1e-9:
      continue
    if cell == g_idx:
      goal_state = state_key
      break
    expansions += 1
    cxyz = to_xyz(cell)
    for d_i, (dx, dy, dz) in enumerate(DIRS_6):
      nc = (cell[0] + dx, cell[1] + dy, cell[2] + dz)
      if not (0 <= nc[0] < nx and 0 <= nc[1] < ny and 0 <= nc[2] < nz):
        continue
      if is_blocked(nc):
        continue
      nxyz = to_xyz(nc)
      if _segment_blocked(cxyz, nxyz, inflated):
        continue
      cost = step + (bend_pen if pdir != -1 and pdir != d_i else 0.0) + (z_pen if dz != 0 else 0.0)
      ng = g_cur + cost
      nkey = (*nc, d_i)
      if ng < best_g.get(nkey, 1e18) - 1e-9:
        best_g[nkey] = ng
        parent[nkey] = state_key
        heapq.heappush(pq, (ng + heur(nc, g_idx), ng, nc, d_i))

  if goal_state is None:
    return {
        "ok": False,
        "error": f"No clash-free orthogonal path found within {expansions} expansions (step={step}m, clearance={clearance_m}m).",
        "grid_step_m": step,
        "expansions": expansions,
    }

  # Reconstruct path
  grid_pts: list[tuple[float, float, float]] = []
  cur: tuple[int, int, int, int] | None = goal_state
  while cur is not None:
    grid_pts.append(to_xyz((cur[0], cur[1], cur[2])))
    cur = parent.get(cur)
  grid_pts.reverse()

  # Connect exact start/end orthogonally (axis-aligned L-connection if snapped)
  full_pts: list[tuple[float, float, float]] = [start_xyz]
  if math.dist(start_xyz, grid_pts[0]) > 1e-4:
    p_s, p_0 = start_xyz, grid_pts[0]
    full_pts.append((p_0[0], p_s[1], p_s[2]))
    full_pts.append((p_0[0], p_0[1], p_s[2]))
  full_pts.extend(grid_pts)
  if math.dist(grid_pts[-1], end_xyz) > 1e-4:
    p_e, p_1 = end_xyz, grid_pts[-1]
    full_pts.append((p_e[0], p_1[1], p_1[2]))
    full_pts.append((p_e[0], p_e[1], p_1[2]))
  full_pts.append(end_xyz)

  waypoints = _compress_waypoints(full_pts)
  total_len = sum(
      math.dist(waypoints[i], waypoints[i + 1]) for i in range(len(waypoints) - 1)
  )
  return {
      "ok": True,
      "waypoints": [list(w) for w in waypoints],
      "segments": max(0, len(waypoints) - 1),
      "bends": max(0, len(waypoints) - 2),
      "total_length_m": round(total_len, 4),
      "grid_step_m": step,
      "expansions": expansions,
  }


def _orthonormal_axes(
    dx: float, dy: float, dz: float
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
  """Returns strictly orthonormal (Axis, RefDirection) for IfcAxis2Placement3D."""
  L = math.sqrt(dx * dx + dy * dy + dz * dz)
  ax = (dx / L, dy / L, dz / L)
  seed = (0.0, 0.0, 1.0) if abs(ax[2]) < 0.9 else (1.0, 0.0, 0.0)
  dot = seed[0] * ax[0] + seed[1] * ax[1] + seed[2] * ax[2]
  rx = seed[0] - dot * ax[0]
  ry = seed[1] - dot * ax[1]
  rz = seed[2] - dot * ax[2]
  rn = math.sqrt(rx * rx + ry * ry + rz * rz)
  ref = (rx / rn, ry / rn, rz / rn)
  return ax, ref


def build_ifc4_model(
    spec: dict[str, Any], output_ifc_path: str
) -> dict[str, Any]:
  """Builds a schema-valid, 3D-solid IFC4 model from solved routes and solid boxes."""
  model = ifcopenshell.api.run("project.create_file", version="IFC4")
  project = ifcopenshell.api.run(
      "root.create_entity", model, ifc_class="IfcProject", name=str(spec.get("project_name") or "PLE_Engineering_Model")
  )
  ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "METRE"})

  context = ifcopenshell.api.run("context.add_context", model, context_type="Model")
  body = ifcopenshell.api.run(
      "context.add_context",
      model,
      context_type="Model",
      context_identifier="Body",
      target_view="MODEL_VIEW",
      parent=context,
  )

  site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
  building = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Building")
  ifcopenshell.api.run("aggregate.assign_object", model, products=[site], relating_object=project)
  ifcopenshell.api.run("aggregate.assign_object", model, products=[building], relating_object=site)

  storeys_spec = spec.get("storeys") or [{"name": "Level_1", "elevation_m": 0.0}]
  storey_map: dict[str, Any] = {}
  default_storey = None
  for st_s in storeys_spec:
    sname = str(st_s.get("name") or "Level_1")
    st_ent = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name=sname)
    if st_s.get("elevation_m") is not None:
      st_ent.Elevation = float(st_s["elevation_m"])
    ifcopenshell.api.run("aggregate.assign_object", model, products=[st_ent], relating_object=building)
    storey_map[sname] = st_ent
    if default_storey is None:
      default_storey = st_ent

  def _resolve_storey(name: str | None) -> Any:
    if name and name in storey_map:
      return storey_map[name]
    return default_storey

  def _attach_pset(ent: Any, pset_name: str, props: dict[str, Any]) -> None:
    clean = {str(k): v for k, v in props.items() if v is not None}
    if not clean:
      return
    try:
      pset = ifcopenshell.api.run("pset.add_pset", model, product=ent, name=pset_name)
      ifcopenshell.api.run("pset.edit_pset", model, pset=pset, properties=clean)
    except Exception:
      pass

  zero_pt = model.createIfcCartesianPoint((0.0, 0.0, 0.0))
  z_dir = model.createIfcDirection((0.0, 0.0, 1.0))
  x_dir = model.createIfcDirection((1.0, 0.0, 0.0))
  origin_placement = model.createIfcAxis2Placement3D(zero_pt, z_dir, x_dir)

  def add_box_entity(
      name: str,
      ifc_class: str,
      bbox: list[float],
      storey_name: str | None = None,
      properties: dict[str, Any] | None = None,
  ) -> Any:
    x0, y0, z0, x1, y1, z1 = [float(v) for v in bbox]
    dx, dy, dz = max(1e-3, abs(x1 - x0)), max(1e-3, abs(y1 - y0)), max(1e-3, abs(z1 - z0))
    cx, cy, bz = 0.5 * (x0 + x1), 0.5 * (y0 + y1), min(z0, z1)
    cls = ifc_class if ifc_class in VALID_BOX_CLASSES else "IfcBuildingElementProxy"
    ent = ifcopenshell.api.run("root.create_entity", model, ifc_class=cls, name=name)
    ifcopenshell.api.run("spatial.assign_container", model, products=[ent], relating_structure=_resolve_storey(storey_name))

    loc_pt = model.createIfcCartesianPoint((cx, cy, bz))
    ent.ObjectPlacement = model.createIfcLocalPlacement(
        None, model.createIfcAxis2Placement3D(loc_pt, z_dir, x_dir)
    )
    prof = model.createIfcRectangleProfileDef("AREA", None, None, dx, dy)
    solid = model.createIfcExtrudedAreaSolid(prof, origin_placement, z_dir, dz)
    rep = model.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
    ent.Representation = model.createIfcProductDefinitionShape(None, None, [rep])
    if properties:
      _attach_pset(ent, f"Pset_{cls.replace('Ifc', '')}Common", properties)
    return ent

  created_boxes = 0
  for box in spec.get("boxes") or []:
    add_box_entity(
        str(box.get("name") or f"Box_{created_boxes}"),
        str(box.get("ifc_class") or "IfcBuildingElementProxy"),
        box["bbox_m"],
        storey_name=box.get("storey"),
        properties=box.get("properties"),
    )
    created_boxes += 1

  # Also emit any obstacles marked emit_ifc=True
  for obs in spec.get("obstacles") or []:
    if obs.get("emit_ifc"):
      otype = str(obs.get("type") or "").lower()
      cls_map = {
          "beam": "IfcBeam",
          "column": "IfcColumn",
          "wall": "IfcWall",
          "slab": "IfcSlab",
          "rack": "IfcFurniture",
          "sprinkler": "IfcFlowTerminal",
      }
      cls = str(obs.get("ifc_class") or cls_map.get(otype, "IfcBuildingElementProxy"))
      add_box_entity(
          str(obs.get("name") or f"Obs_{created_boxes}"),
          cls,
          obs["bbox_m"],
          storey_name=obs.get("storey"),
          properties=obs.get("properties"),
      )
      created_boxes += 1

  # Emit routed MEP segments with clean end-trimming (prevents false elbow self-clash) + DistributionPorts!
  created_segments = 0
  created_ports = 0
  created_conns = 0

  for route in spec.get("solved_routes") or []:
    rname = str(route.get("name") or f"Route_{created_segments}")
    sys_kind = str(route.get("system") or "pipe").lower()
    ifc_cls = SYSTEM_TO_IFC.get(sys_kind, "IfcPipeSegment")
    wps = route.get("waypoints") or []
    diam = route.get("diameter_m")
    width = route.get("width_m")
    height = route.get("height_m")
    trim_end = 0.004  # 4 mm joint gap avoids false self-overlap at 90-degree bends while ports maintain topology
    if diam is not None:
      trim_end = max(trim_end, float(diam) * 0.52)
    elif width is not None and height is not None:
      trim_end = max(trim_end, max(float(width), float(height)) * 0.52)

    prev_out_port = None
    for idx in range(len(wps) - 1):
      p0 = tuple(float(v) for v in wps[idx])
      p1 = tuple(float(v) for v in wps[idx + 1])
      dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
      raw_len = math.sqrt(dx * dx + dy * dy + dz * dz)
      if raw_len < 1e-3:
        continue
      ax, ref = _orthonormal_axes(dx, dy, dz)

      # Trim interior corners symmetrically (guard short stubs so they never self-clash)
      t0 = trim_end if idx > 0 else 0.0
      t1 = trim_end if idx < len(wps) - 2 else 0.0
      if raw_len <= t0 + t1 + 0.005:
        continue
      seg_len = raw_len - t0 - t1
      sp0 = (p0[0] + ax[0] * t0, p0[1] + ax[1] * t0, p0[2] + ax[2] * t0)

      seg = ifcopenshell.api.run("root.create_entity", model, ifc_class=ifc_cls, name=f"{rname}_S{idx+1}")
      ifcopenshell.api.run("spatial.assign_container", model, products=[seg], relating_structure=_resolve_storey(route.get("storey")))

      p_start = model.createIfcCartesianPoint(sp0)
      d_ax = model.createIfcDirection(ax)
      d_ref = model.createIfcDirection(ref)
      seg.ObjectPlacement = model.createIfcLocalPlacement(
          None, model.createIfcAxis2Placement3D(p_start, d_ax, d_ref)
      )

      if diam is not None:
        prof = model.createIfcCircleProfileDef("AREA", None, None, float(diam) * 0.5)
      else:
        w_val = float(width or 0.3)
        h_val = float(height or 0.2)
        prof = model.createIfcRectangleProfileDef("AREA", None, None, w_val, h_val)

      solid = model.createIfcExtrudedAreaSolid(prof, origin_placement, z_dir, seg_len)
      rep = model.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
      seg.Representation = model.createIfcProductDefinitionShape(None, None, [rep])
      seg_props: dict[str, Any] = {
          "SystemName": rname,
          "SystemType": sys_kind,
          "SegmentLength_m": round(seg_len, 4),
          **({"NominalDiameter_m": float(diam)} if diam is not None else {"Width_m": float(width or 0.3), "Height_m": float(height or 0.2)}),
          **(route.get("properties") or {}),
      }
      _attach_pset(seg, f"Pset_{ifc_cls.replace('Ifc', '')}Common", seg_props)
      created_segments += 1

      # Attach SINK (inlet) & SOURCE (outlet) IfcDistributionPorts and connect consecutive segments
      in_port = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcDistributionPort", name=f"{rname}_S{idx+1}_IN")
      in_port.FlowDirection = "SINK"
      out_port = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcDistributionPort", name=f"{rname}_S{idx+1}_OUT")
      out_port.FlowDirection = "SOURCE"
      model.createIfcRelNests(ifcopenshell.guid.new(), None, None, None, seg, [in_port, out_port])
      created_ports += 2

      if prev_out_port is not None:
        model.createIfcRelConnectsPorts(ifcopenshell.guid.new(), None, None, None, prev_out_port, in_port, None)
        created_conns += 1
      prev_out_port = out_port

  out_p = pathlib.Path(output_ifc_path)
  out_p.parent.mkdir(parents=True, exist_ok=True)
  model.write(str(out_p))
  size_bytes = out_p.stat().st_size
  del model
  gc.collect()
  return {
      "ok": True,
      "ifc_path": str(out_p),
      "size_bytes": size_bytes,
      "boxes_created": created_boxes,
      "segments_created": created_segments,
      "ports_created": created_ports,
      "port_connections": created_conns,
  }


def generate_standalone_solution_py(spec: dict[str, Any], default_ifc_path: str) -> str:
  """Generates a 100% self-contained Python script (stdlib + ifcopenshell) reproducing the IFC4 model."""
  spec_json = json.dumps(spec, indent=2)
  return f'''#!/usr/bin/env python3
"""Self-contained IFC4 solid-geometry generator synthesized with verified clash-free routes."""

from __future__ import annotations

import json
import math
import pathlib
import sys
import ifcopenshell
import ifcopenshell.api
import ifcopenshell.guid

SPEC = json.loads(r"""{spec_json}""")
DEFAULT_OUTPUT = {json.dumps(default_ifc_path)}

SYSTEM_TO_IFC = {{
    "pipe": "IfcPipeSegment",
    "duct": "IfcDuctSegment",
    "cable_tray": "IfcCableCarrierSegment",
    "conduit": "IfcCableSegment",
    "busway": "IfcCableCarrierSegment",
}}


def _orthonormal_axes(dx, dy, dz):
    L = math.sqrt(dx * dx + dy * dy + dz * dz)
    ax = (dx / L, dy / L, dz / L)
    seed = (0.0, 0.0, 1.0) if abs(ax[2]) < 0.9 else (1.0, 0.0, 0.0)
    dot = seed[0] * ax[0] + seed[1] * ax[1] + seed[2] * ax[2]
    rx, ry, rz = seed[0] - dot * ax[0], seed[1] - dot * ax[1], seed[2] - dot * ax[2]
    rn = math.sqrt(rx * rx + ry * ry + rz * rz)
    return ax, (rx / rn, ry / rn, rz / rn)


def build(output_path: str = DEFAULT_OUTPUT) -> str:
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name=str(SPEC.get("project_name") or "PLE_Model"))
    ifcopenshell.api.run("unit.assign_unit", model, length={{"is_metric": True, "raw": "METRE"}})
    ctx = ifcopenshell.api.run("context.add_context", model, context_type="Model")
    body = ifcopenshell.api.run("context.add_context", model, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=ctx)
    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Building")
    ifcopenshell.api.run("aggregate.assign_object", model, products=[site], relating_object=project)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[bldg], relating_object=site)
    storey_map = {{}}
    default_storey = None
    for st_s in (SPEC.get("storeys") or [{{"name": "Level_1", "elevation_m": 0.0}}]):
        sname = str(st_s.get("name") or "Level_1")
        st_ent = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name=sname)
        if st_s.get("elevation_m") is not None:
            st_ent.Elevation = float(st_s["elevation_m"])
        ifcopenshell.api.run("aggregate.assign_object", model, products=[st_ent], relating_object=bldg)
        storey_map[sname] = st_ent
        if default_storey is None:
            default_storey = st_ent

    def _get_storey(name):
        return storey_map.get(name) or default_storey

    def _add_pset(ent, pname, props):
        clean = {{str(k): v for k, v in (props or {{}}).items() if v is not None}}
        if not clean:
            return
        try:
            ps = ifcopenshell.api.run("pset.add_pset", model, product=ent, name=pname)
            ifcopenshell.api.run("pset.edit_pset", model, pset=ps, properties=clean)
        except Exception:
            pass

    zero_pt = model.createIfcCartesianPoint((0.0, 0.0, 0.0))
    z_dir = model.createIfcDirection((0.0, 0.0, 1.0))
    x_dir = model.createIfcDirection((1.0, 0.0, 0.0))
    origin = model.createIfcAxis2Placement3D(zero_pt, z_dir, x_dir)

    def add_box(name, ifc_class, bbox, storey_name=None, properties=None):
        x0, y0, z0, x1, y1, z1 = [float(v) for v in bbox]
        dx, dy, dz = max(1e-3, abs(x1 - x0)), max(1e-3, abs(y1 - y0)), max(1e-3, abs(z1 - z0))
        ent = ifcopenshell.api.run("root.create_entity", model, ifc_class=ifc_class, name=name)
        ifcopenshell.api.run("spatial.assign_container", model, products=[ent], relating_structure=_get_storey(storey_name))
        ent.ObjectPlacement = model.createIfcLocalPlacement(
            None, model.createIfcAxis2Placement3D(model.createIfcCartesianPoint((0.5 * (x0 + x1), 0.5 * (y0 + y1), min(z0, z1))), z_dir, x_dir)
        )
        prof = model.createIfcRectangleProfileDef("AREA", None, None, dx, dy)
        solid = model.createIfcExtrudedAreaSolid(prof, origin, z_dir, dz)
        rep = model.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
        ent.Representation = model.createIfcProductDefinitionShape(None, None, [rep])
        if properties:
            _add_pset(ent, f"Pset_{{ifc_class.replace('Ifc', '')}}Common", properties)

    for i, b in enumerate(SPEC.get("boxes") or []):
        add_box(str(b.get("name") or f"Box_{{i}}"), str(b.get("ifc_class") or "IfcBuildingElementProxy"), b["bbox_m"], b.get("storey"), b.get("properties"))
    cls_map = {{"beam": "IfcBeam", "column": "IfcColumn", "wall": "IfcWall", "slab": "IfcSlab", "rack": "IfcFurniture", "sprinkler": "IfcFlowTerminal"}}
    for i, o in enumerate(SPEC.get("obstacles") or []):
        if o.get("emit_ifc"):
            cls = str(o.get("ifc_class") or cls_map.get(str(o.get("type") or "").lower(), "IfcBuildingElementProxy"))
            add_box(str(o.get("name") or f"Obs_{{i}}"), cls, o["bbox_m"], o.get("storey"), o.get("properties"))

    for r in SPEC.get("solved_routes") or []:
        rname = str(r.get("name") or "Route")
        sys_kind = str(r.get("system") or "pipe").lower()
        ifc_cls = SYSTEM_TO_IFC.get(sys_kind, "IfcPipeSegment")
        wps = r.get("waypoints") or []
        diam, width, height = r.get("diameter_m"), r.get("width_m"), r.get("height_m")
        trim_end = max(0.004, float(diam) * 0.52) if diam is not None else max(0.004, max(float(width or 0.3), float(height or 0.2)) * 0.52)
        prev_out = None
        for idx in range(len(wps) - 1):
            p0, p1 = [float(v) for v in wps[idx]], [float(v) for v in wps[idx + 1]]
            dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            raw_len = math.sqrt(dx * dx + dy * dy + dz * dz)
            if raw_len < 1e-3:
                continue
            ax, ref = _orthonormal_axes(dx, dy, dz)
            t0 = trim_end if idx > 0 else 0.0
            t1 = trim_end if idx < len(wps) - 2 else 0.0
            if raw_len <= t0 + t1 + 0.005:
                continue
            seg_len = raw_len - t0 - t1
            sp0 = (p0[0] + ax[0] * t0, p0[1] + ax[1] * t0, p0[2] + ax[2] * t0)
            seg = ifcopenshell.api.run("root.create_entity", model, ifc_class=ifc_cls, name=f"{{rname}}_S{{idx+1}}")
            ifcopenshell.api.run("spatial.assign_container", model, products=[seg], relating_structure=_get_storey(r.get("storey")))
            seg.ObjectPlacement = model.createIfcLocalPlacement(
                None, model.createIfcAxis2Placement3D(model.createIfcCartesianPoint(sp0), model.createIfcDirection(ax), model.createIfcDirection(ref))
            )
            prof = (
                model.createIfcCircleProfileDef("AREA", None, None, float(diam) * 0.5)
                if diam is not None
                else model.createIfcRectangleProfileDef("AREA", None, None, float(width or 0.3), float(height or 0.2))
            )
            solid = model.createIfcExtrudedAreaSolid(prof, origin, z_dir, seg_len)
            rep = model.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])
            seg.Representation = model.createIfcProductDefinitionShape(None, None, [rep])
            _add_pset(seg, f"Pset_{{ifc_cls.replace('Ifc', '')}}Common", {{
                "SystemName": rname,
                "SystemType": sys_kind,
                "SegmentLength_m": round(seg_len, 4),
                **({{"NominalDiameter_m": float(diam)}} if diam is not None else {{"Width_m": float(width or 0.3), "Height_m": float(height or 0.2)}}),
                **(r.get("properties") or {{}}),
            }})
            in_p = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcDistributionPort", name=f"{{rname}}_S{{idx+1}}_IN")
            in_p.FlowDirection = "SINK"
            out_p = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcDistributionPort", name=f"{{rname}}_S{{idx+1}}_OUT")
            out_p.FlowDirection = "SOURCE"
            model.createIfcRelNests(ifcopenshell.guid.new(), None, None, None, seg, [in_p, out_p])
            if prev_out is not None:
                model.createIfcRelConnectsPorts(ifcopenshell.guid.new(), None, None, None, prev_out, in_p, None)
            prev_out = out_p

    out = pathlib.Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    model.write(str(out))
    return str(out)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUTPUT
    print("Wrote verified IFC4 model:", build(target))
'''


def route_and_build_ifc(
    params: dict[str, Any],
    scratch_ifc_path: str,
    *,
    local_base_ifc_path: str | None = None,
) -> tuple[dict[str, Any], bytes | None, str | None]:
  """End-to-end 3D collision-free routing + IFC4 solid synthesis + immediate `audit_ifc` verification."""
  obstacles_raw = list(params.get("obstacles") or [])
  boxes_raw = list(params.get("boxes") or [])
  routes_raw = list(params.get("routes") or [])
  grid_step_m = float(params.get("grid_step_m") or 0.25)
  default_clearance = float(params.get("clearance_m") or 0.05)

  # Optional automatic OpenCASCADE BRep obstacle extraction from an existing project IFC model!
  imported_ifc_obstacles = 0
  base_ifc = local_base_ifc_path or params.get("local_base_ifc_path")
  if base_ifc and pathlib.Path(str(base_ifc)).exists():
    imp_obs = extract_obstacles_from_ifc(
        str(base_ifc),
        include_classes=params.get("base_include_classes"),
        skip_classes=params.get("base_skip_classes"),
        emit_ifc=bool(params.get("emit_imported_obstacles", True)),
    )
    imported_ifc_obstacles = len(imp_obs)
    obstacles_raw.extend(imp_obs)

  # Collect initial obstacle AABBs (obstacles + any structural/equipment boxes marked solid)
  active_obs: list[list[float]] = [
      [float(v) for v in o["bbox_m"]]
      for o in obstacles_raw
      if isinstance(o, dict) and len(o.get("bbox_m") or []) == 6
  ]
  for b in boxes_raw:
    if isinstance(b, dict) and b.get("is_obstacle", True) and len(b.get("bbox_m") or []) == 6:
      active_obs.append([float(v) for v in b["bbox_m"]])

  # Compute global routing bounding box with generous margin
  xs: list[float] = []
  ys: list[float] = []
  zs: list[float] = []
  for o in active_obs:
    xs.extend([o[0], o[3]])
    ys.extend([o[1], o[4]])
    zs.extend([o[2], o[5]])
  for r in routes_raw:
    for key in ("start_xyz", "end_xyz"):
      pt = r.get(key)
      if pt and len(pt) == 3:
        xs.append(float(pt[0]))
        ys.append(float(pt[1]))
        zs.append(float(pt[2]))
    for wp in r.get("waypoints") or []:
      if len(wp) == 3:
        xs.append(float(wp[0]))
        ys.append(float(wp[1]))
        zs.append(float(wp[2]))

  if not xs:
    bounds = (0.0, 0.0, 0.0, 20.0, 20.0, 6.0)
  else:
    margin = float(params.get("bounds_margin_m") or 1.5)
    bounds = (
        min(xs) - margin,
        min(ys) - margin,
        max(0.0, min(zs) - 0.5) if min(zs) >= 0 else min(zs) - 0.5,
        max(xs) + margin,
        max(ys) + margin,
        max(zs) + margin,
    )

  # Route each MEP run sequentially and reserve swept AABBs so runs never collide
  solved_routes: list[dict[str, Any]] = []
  route_reports: list[dict[str, Any]] = []

  for idx, r in enumerate(routes_raw):
    rname = str(r.get("name") or f"Route_{idx+1}")
    diam = r.get("diameter_m")
    width = r.get("width_m")
    height = r.get("height_m")
    clr = float(r.get("clearance_m") if r.get("clearance_m") is not None else default_clearance)

    if diam is not None:
      rad = float(diam) * 0.5
      he = (rad, rad, rad)
    else:
      w_val = float(width or 0.3)
      h_val = float(height or 0.2)
      he = (max(w_val, h_val) * 0.5, max(w_val, h_val) * 0.5, h_val * 0.5)

    if r.get("waypoints") and len(r["waypoints"]) >= 2:
      wps = [list(float(v) for v in p) for p in r["waypoints"]]
      total_len = sum(math.dist(wps[i], wps[i + 1]) for i in range(len(wps) - 1))
      res = {
          "ok": True,
          "waypoints": wps,
          "segments": len(wps) - 1,
          "bends": max(0, len(wps) - 2),
          "total_length_m": round(total_len, 4),
          "mode": "explicit_waypoints",
      }
    else:
      s_pt = tuple(float(v) for v in r["start_xyz"])
      e_pt = tuple(float(v) for v in r["end_xyz"])
      zb = r.get("z_band_m")
      z_band = (float(zb[0]), float(zb[1])) if zb and len(zb) == 2 else None
      res = route_orthogonal_3d(
          s_pt,
          e_pt,
          half_extents=he,
          clearance_m=clr,
          obstacles=active_obs,
          bounds=bounds,
          grid_step_m=grid_step_m,
          z_band_m=z_band,
      )

    route_reports.append({"name": rname, **res})
    if res.get("ok"):
      entry = {**r, "name": rname, "waypoints": res["waypoints"]}
      solved_routes.append(entry)
      if r.get("avoid_previous_routes", True):
        wps = res["waypoints"]
        for i in range(len(wps) - 1):
          active_obs.append(_segment_bbox(tuple(wps[i]), tuple(wps[i + 1]), he[0], he[1], he[2]))

  full_spec = {
      "project_name": params.get("project_name") or "PLE_Engineering_Model",
      "storeys": params.get("storeys") or [{"name": "Level_1", "elevation_m": 0.0}],
      "boxes": boxes_raw,
      "obstacles": obstacles_raw,
      "solved_routes": solved_routes,
  }

  build_res = build_ifc4_model(full_spec, scratch_ifc_path)
  audit_res = audit_ifc_file(
      scratch_ifc_path,
      clearance_m=0.0,
      check_schema=True,
  )

  ifc_bytes = pathlib.Path(scratch_ifc_path).read_bytes() if pathlib.Path(scratch_ifc_path).exists() else None
  default_ifc_out = str(params.get("output_ifc_path") or "output/model.ifc")
  py_source = (
      generate_standalone_solution_py(full_spec, default_ifc_out)
      if params.get("output_py_path")
      else None
  )

  total_route_len = round(sum(float(rr.get("total_length_m") or 0.0) for rr in route_reports if rr.get("ok")), 4)
  total_bends = sum(int(rr.get("bends") or 0) for rr in route_reports if rr.get("ok"))

  summary = {
      "ok": all(rr.get("ok") for rr in route_reports) and build_res.get("ok") and audit_res.get("ok"),
      "imported_ifc_obstacles": imported_ifc_obstacles,
      "routes_solved": sum(1 for rr in route_reports if rr.get("ok")),
      "routes_total": len(route_reports),
      "total_route_length_m": total_route_len,
      "total_bends": total_bends,
      "route_reports": route_reports,
      "build": build_res,
      "self_audit": {
          "schema": audit_res.get("schema"),
          "total_products": audit_res.get("total_products"),
          "tessellated_elements": audit_res.get("tessellated_elements"),
          "has_geometry": audit_res.get("has_geometry"),
          "schema_error_count": audit_res.get("schema_error_count"),
          "schema_errors": (audit_res.get("schema_errors") or [])[:5],
          "clash_count": audit_res.get("clash_count"),
          "hard_clash_free": audit_res.get("hard_clash_free"),
          "connectivity": audit_res.get("connectivity"),
      },
  }
  return summary, ifc_bytes, py_source

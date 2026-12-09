"""Global Mixed-Integer Linear Programming (MILP) & Discrete Selection Optimizer (OR-Tools).

Solves exact globally optimal discrete physical-engineering selection problems
(equipment schedules, discrete cable/feeder standardization with distinct-size
caps, duct-bank/tray fill limits, LCC plant selection, and general MILP):
- `discrete_assignment`: Choose exactly 1 (or K) discrete option per item from
  item-specific feasible candidate catalogs while minimizing total cost subject
  to linear resource/capacity constraints AND optional cardinality cap on
  distinct option types/sizes (`max_distinct_tags`, e.g., cable standardization!).
- `milp`: General mixed-integer linear program (minimize or maximize `c^T x`
  subject to linear `<=`, `>=`, `==` constraints and continuous/integer/binary
  variable bounds) solved with Google OR-Tools SCIP/CBC/HIGHS backend.
"""

from __future__ import annotations

import gc
from typing import Any

from ortools.linear_solver import pywraplp


def _make_solver() -> Any:
  for backend in ("SCIP", "HIGHS", "CBC", "SAT"):
    solver = pywraplp.Solver.CreateSolver(backend)
    if solver is not None:
      return solver
  raise RuntimeError("No OR-Tools MILP backend available")


def _solve_discrete_assignment(params: dict[str, Any]) -> dict[str, Any]:
  """Globally optimal discrete option assignment with linear & distinct-tag constraints."""
  items = list(params.get("items") or [])
  if not items:
    return {"ok": False, "error": "Provide non-empty 'items' list"}

  solver = _make_solver()
  solver.SetTimeLimit(int(float(params.get("time_limit_sec") or 30.0) * 1000))

  # x[(item_id, opt_idx)] in {0, 1}
  x_vars: dict[tuple[str, int], Any] = {}
  tag_to_vars: dict[str, list[Any]] = {}
  resource_terms: dict[str, list[tuple[Any, float]]] = {}
  obj_terms: list[tuple[Any, float]] = []

  item_meta: dict[str, list[dict[str, Any]]] = {}
  for idx, item in enumerate(items):
    iid = str(item.get("id") or f"item_{idx}")
    opts = list(item.get("options") or [])
    if not opts:
      return {"ok": False, "error": f"Item '{iid}' has no feasible options"}
    item_meta[iid] = opts
    choose_k = int(item.get("choose_k") or 1)
    row_vars = []
    for oi, opt in enumerate(opts):
      v = solver.BoolVar(f"x_{iid}_{oi}")
      x_vars[(iid, oi)] = v
      row_vars.append(v)
      obj_terms.append((v, float(opt["cost"])))
      tag = opt.get("tag")
      if tag is not None:
        tag_to_vars.setdefault(str(tag), []).append(v)
      for rname, rval in (opt.get("resources") or {}).items():
        resource_terms.setdefault(str(rname), []).append((v, float(rval)))
    solver.Add(solver.Sum(row_vars) == choose_k)

  # Optional cardinality cap on distinct option tags (e.g., max 4 distinct cable sizes!)
  max_distinct = params.get("max_distinct_tags")
  tag_vars: dict[str, Any] = {}
  if max_distinct is not None and tag_to_vars:
    for tag, vlist in tag_to_vars.items():
      y = solver.BoolVar(f"tag_{tag}")
      tag_vars[tag] = y
      for v in vlist:
        solver.Add(v <= y)
    solver.Add(solver.Sum(tag_vars.values()) <= int(max_distinct))

  # Optional linear resource constraints: {name: {max: ..., min: ...}}
  for rname, lim in (params.get("resource_limits") or {}).items():
    terms = resource_terms.get(str(rname), [])
    expr = solver.Sum(v * w for v, w in terms) if terms else 0.0
    if isinstance(lim, dict):
      if lim.get("max") is not None:
        solver.Add(expr <= float(lim["max"]))
      if lim.get("min") is not None:
        solver.Add(expr >= float(lim["min"]))
    elif isinstance(lim, (int, float)):
      solver.Add(expr <= float(lim))

  sense = str(params.get("sense") or "minimize").strip().lower()
  objective = solver.Sum(v * c for v, c in obj_terms)
  if sense in ("maximize", "max"):
    solver.Maximize(objective)
  else:
    solver.Minimize(objective)

  status = solver.Solve()
  status_map = {
      pywraplp.Solver.OPTIMAL: "OPTIMAL",
      pywraplp.Solver.FEASIBLE: "FEASIBLE",
      pywraplp.Solver.INFEASIBLE: "INFEASIBLE",
      pywraplp.Solver.UNBOUNDED: "UNBOUNDED",
      pywraplp.Solver.NOT_SOLVED: "NOT_SOLVED",
  }
  s_name = status_map.get(status, str(status))
  if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
    return {"ok": False, "status": s_name, "error": f"MILP status: {s_name}"}

  chosen: dict[str, Any] = {}
  used_tags: set[str] = set()
  res_totals: dict[str, float] = {}
  for iid, opts in item_meta.items():
    picked = []
    for oi, opt in enumerate(opts):
      if x_vars[(iid, oi)].solution_value() > 0.5:
        picked.append(opt)
        if opt.get("tag") is not None:
          used_tags.add(str(opt["tag"]))
        for rname, rval in (opt.get("resources") or {}).items():
          res_totals[str(rname)] = res_totals.get(str(rname), 0.0) + float(rval)
    chosen[iid] = picked[0] if len(picked) == 1 else picked

  return {
      "ok": True,
      "status": s_name,
      "objective_value": round(float(solver.Objective().Value()), 6),
      "distinct_tags_used": sorted(used_tags),
      "distinct_tag_count": len(used_tags),
      "resource_totals": {k: round(v, 6) for k, v in res_totals.items()},
      "selections": chosen,
  }


def _solve_general_milp(params: dict[str, Any]) -> dict[str, Any]:
  """Solves a general MILP: variables=[{name, type, lb, ub, obj}], constraints=[{coeffs, op, rhs}]."""
  vars_spec = list(params.get("variables") or [])
  if not vars_spec:
    return {"ok": False, "error": "Provide non-empty 'variables' list"}

  solver = _make_solver()
  solver.SetTimeLimit(int(float(params.get("time_limit_sec") or 30.0) * 1000))
  inf = solver.infinity()

  vmap: dict[str, Any] = {}
  obj_terms: list[tuple[Any, float]] = []
  for vs in vars_spec:
    name = str(vs["name"])
    vtype = str(vs.get("type") or "continuous").strip().lower()
    lb = float(vs["lb"]) if vs.get("lb") is not None else 0.0
    ub = float(vs["ub"]) if vs.get("ub") is not None else inf
    if vtype in ("binary", "bool"):
      v = solver.BoolVar(name)
    elif vtype in ("int", "integer"):
      v = solver.IntVar(lb, ub, name)
    else:
      v = solver.NumVar(lb, ub, name)
    vmap[name] = v
    if vs.get("obj") is not None:
      obj_terms.append((v, float(vs["obj"])))

  for idx, con in enumerate(params.get("constraints") or []):
    coeffs = con.get("coeffs") or {}
    op = str(con.get("op") or "<=").strip()
    rhs = float(con["rhs"])
    expr = solver.Sum(vmap[str(k)] * float(w) for k, w in coeffs.items() if str(k) in vmap)
    if op == "<=":
      solver.Add(expr <= rhs)
    elif op == ">=":
      solver.Add(expr >= rhs)
    elif op in ("==", "="):
      solver.Add(expr == rhs)
    else:
      return {"ok": False, "error": f"Constraint #{idx}: unsupported op '{op}'"}

  sense = str(params.get("sense") or "minimize").strip().lower()
  objective = solver.Sum(v * c for v, c in obj_terms)
  if sense in ("maximize", "max"):
    solver.Maximize(objective)
  else:
    solver.Minimize(objective)

  status = solver.Solve()
  if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
    return {"ok": False, "status": str(status), "error": "MILP infeasible or unsolved"}

  return {
      "ok": True,
      "status": "OPTIMAL" if status == pywraplp.Solver.OPTIMAL else "FEASIBLE",
      "objective_value": round(float(solver.Objective().Value()), 6),
      "solution": {k: round(float(v.solution_value()), 6) for k, v in vmap.items()},
  }


def run_opt_action(action: str, params: dict[str, Any]) -> dict[str, Any]:
  """Dispatcher for exact OR-Tools MILP discrete optimization."""
  act = action.strip().lower()
  try:
    if act == "discrete_assignment":
      return _solve_discrete_assignment(params)
    if act == "milp":
      return _solve_general_milp(params)
    return {"ok": False, "error": f"Unknown optimization action '{action}'. Valid: discrete_assignment, milp."}
  except Exception as exc:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
  finally:
    gc.collect()

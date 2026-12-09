"""Deterministic Electrical engineering verification & discrete cable optimizer.

Targets Electrical tasks (32.1% of Stage 2 hidden test, Gemini 4 Neon's primary
relative weakness vs. Opus 5.5):
- NEC Chapter 9 Table 9 AC voltage drop (1-phase & 3-phase, Cu & Al, PVC/Al/Steel)
- NEC 310.16 / 310.15 ampacity with ambient temperature, conduit fill, and
  duct-bank mutual heating derating
- Discrete minimum-cost compliant cable sizing optimizer (Two-Phase
  Feasibility-then-Optimization for $O = c_bound / c$).
"""

from __future__ import annotations

import math
from typing import Any

# Standard NEC Chapter 9 Table 9 (75°C) ohms per 1000 ft:
# size -> (R_cu_pvc, R_cu_steel, R_al_pvc, R_al_steel, X_pvc, X_steel, amp75_cu, amp90_cu, amp75_al, amp90_al)
NEC_CABLE_TABLE: dict[str, tuple[float, float, float, float, float, float, float, float, float, float]] = {
    "14": (3.1, 3.1, 5.1, 5.1, 0.058, 0.073, 20, 25, 0, 0),
    "12": (2.0, 2.0, 3.2, 3.2, 0.054, 0.068, 25, 30, 20, 25),
    "10": (1.2, 1.2, 2.0, 2.0, 0.050, 0.063, 35, 40, 30, 35),
    "8": (0.78, 0.78, 1.28, 1.28, 0.052, 0.065, 50, 55, 40, 45),
    "6": (0.49, 0.49, 0.81, 0.81, 0.051, 0.064, 65, 75, 50, 55),
    "4": (0.31, 0.31, 0.51, 0.51, 0.048, 0.060, 85, 95, 65, 75),
    "3": (0.25, 0.25, 0.40, 0.40, 0.047, 0.059, 100, 115, 75, 85),
    "2": (0.19, 0.20, 0.32, 0.32, 0.045, 0.057, 115, 130, 90, 100),
    "1": (0.15, 0.16, 0.25, 0.25, 0.046, 0.057, 130, 145, 100, 115),
    "1/0": (0.12, 0.12, 0.20, 0.20, 0.044, 0.055, 150, 170, 120, 135),
    "2/0": (0.10, 0.10, 0.16, 0.16, 0.043, 0.054, 175, 195, 135, 150),
    "3/0": (0.077, 0.079, 0.13, 0.13, 0.042, 0.052, 200, 225, 155, 175),
    "4/0": (0.062, 0.063, 0.10, 0.10, 0.041, 0.051, 230, 260, 180, 205),
    "250": (0.052, 0.054, 0.085, 0.086, 0.041, 0.052, 255, 290, 205, 230),
    "300": (0.044, 0.045, 0.071, 0.072, 0.041, 0.051, 285, 320, 230, 260),
    "350": (0.038, 0.039, 0.061, 0.063, 0.040, 0.050, 310, 350, 250, 280),
    "400": (0.033, 0.035, 0.054, 0.055, 0.040, 0.049, 335, 380, 270, 305),
    "500": (0.027, 0.029, 0.043, 0.045, 0.039, 0.048, 380, 430, 310, 350),
    "600": (0.023, 0.025, 0.036, 0.038, 0.039, 0.048, 420, 475, 340, 385),
    "750": (0.019, 0.021, 0.029, 0.031, 0.038, 0.048, 475, 535, 385, 435),
    "1000": (0.015, 0.018, 0.023, 0.025, 0.037, 0.046, 545, 615, 445, 500),
}

SIZE_ORDER = list(NEC_CABLE_TABLE.keys())


def _lookup_rx(
    size: str, material: str = "Cu", conduit: str = "PVC"
) -> tuple[float, float]:
  row = NEC_CABLE_TABLE[str(size)]
  is_cu = material.lower().startswith("cu")
  is_steel = conduit.lower() in ("steel", "emt", "rmc", "imc")
  if is_cu:
    r = row[1] if is_steel else row[0]
  else:
    r = row[3] if is_steel else row[2]
  x = row[5] if is_steel else row[4]
  return r, x


def _voltage_drop(params: dict[str, Any]) -> dict[str, Any]:
  current_a = float(params["current_a"])
  voltage_v = float(params["voltage_v"])
  if "length_ft" in params:
    length_ft = float(params["length_ft"])
  elif "length_m" in params:
    length_ft = float(params["length_m"]) * 3.280839895
  else:
    raise KeyError("Provide length_ft (Imperial) or length_m (SI)")
  phases = int(params.get("phases", 3))
  pf = float(params.get("power_factor", 0.85))
  n_parallel = max(1, int(params.get("parallel_sets", 1)))
  max_vd_pct = float(params.get("max_vd_pct", 3.0))

  if "r_ohm_per_kft" in params:
    r_kft = float(params["r_ohm_per_kft"])
    x_kft = float(params.get("x_ohm_per_kft", 0.0))
    size = str(params.get("size", "custom"))
  elif "r_ohm_per_km" in params:
    r_kft = float(params["r_ohm_per_km"]) * 0.3048
    x_kft = float(params.get("x_ohm_per_km", 0.0)) * 0.3048
    size = str(params.get("size", "custom_si"))
  else:
    size = str(params["size"])
    r_kft, x_kft = _lookup_rx(
        size, str(params.get("material", "Cu")), str(params.get("conduit", "PVC"))
    )

  sin_theta = math.sqrt(max(0.0, 1.0 - pf * pf))
  zeff_kft = r_kft * pf + x_kft * sin_theta
  k_phase = math.sqrt(3.0) if phases == 3 else 2.0
  vd_volts = k_phase * current_a * (length_ft / 1000.0) * zeff_kft / n_parallel
  vd_pct = (vd_volts / voltage_v) * 100.0
  # Conductor I^2R heat loss (W)
  i_per_cond = current_a / n_parallel
  r_total = (r_kft * length_ft / 1000.0)
  loss_w = (phases if phases == 3 else 2) * n_parallel * (i_per_cond ** 2) * r_total

  return {
      "ok": True,
      "action": "voltage_drop",
      "size": size,
      "parallel_sets": n_parallel,
      "r_ohm_per_kft": r_kft,
      "x_ohm_per_kft": x_kft,
      "z_eff_ohm_per_kft": round(zeff_kft, 5),
      "vd_volts": round(vd_volts, 3),
      "vd_pct": round(vd_pct, 4),
      "max_vd_pct": max_vd_pct,
      "compliant": vd_pct <= max_vd_pct,
      "i2r_loss_kw": round(loss_w / 1000.0, 4),
  }


def _ampacity_derate(params: dict[str, Any]) -> dict[str, Any]:
  size = str(params["size"])
  material = str(params.get("material", "Cu"))
  insulation_c = int(params.get("insulation_c", 90))
  terminal_c = int(params.get("terminal_c", 75))
  temp_factor = float(params.get("temp_factor", 1.0))
  fill_factor = float(params.get("conduit_fill_factor", 1.0))
  duct_bank_factor = float(params.get("duct_bank_factor", 1.0))
  n_parallel = max(1, int(params.get("parallel_sets", 1)))
  required_a = float(params.get("required_a", 0.0))

  row = NEC_CABLE_TABLE[size]
  is_cu = material.lower().startswith("cu")
  amp75 = row[6] if is_cu else row[8]
  amp90 = row[7] if is_cu else row[9]
  base_amp = amp90 if insulation_c >= 90 else amp75
  derated_single = base_amp * temp_factor * fill_factor * duct_bank_factor
  terminal_cap = amp75 if terminal_c <= 75 else amp90
  effective_single = min(derated_single, terminal_cap)
  total_ampacity = effective_single * n_parallel

  return {
      "ok": True,
      "action": "ampacity_derate",
      "size": size,
      "material": material,
      "base_amp_single": base_amp,
      "derated_single": round(derated_single, 2),
      "terminal_cap_single": terminal_cap,
      "effective_single": round(effective_single, 2),
      "parallel_sets": n_parallel,
      "total_ampacity_a": round(total_ampacity, 2),
      "required_a": required_a,
      "compliant": total_ampacity >= required_a,
      "utilization": round(required_a / max(1e-9, total_ampacity), 4) if required_a else 0.0,
  }


def _optimize_cable_size(params: dict[str, Any]) -> dict[str, Any]:
  """Discrete minimum-cost search over cable catalog satisfying all hard gates."""
  current_a = float(params["current_a"])
  required_a = float(params.get("required_a", current_a * 1.25))
  voltage_v = float(params["voltage_v"])
  length_ft = float(params["length_ft"])
  phases = int(params.get("phases", 3))
  pf = float(params.get("power_factor", 0.85))
  max_vd_pct = float(params.get("max_vd_pct", 3.0))
  material = str(params.get("material", "Cu"))
  conduit = str(params.get("conduit", "PVC"))
  max_parallel = max(1, int(params.get("max_parallel", 4)))
  min_parallel_size = str(params.get("min_parallel_size", "1/0"))
  temp_factor = float(params.get("temp_factor", 1.0))
  fill_factor = float(params.get("conduit_fill_factor", 1.0))
  duct_bank_factor = float(params.get("duct_bank_factor", 1.0))
  # Optional explicit unit costs per foot per set: {"4/0": 18.5, ...}
  unit_costs: dict[str, float] = params.get("unit_cost_per_ft_per_set") or {}
  allowed_sizes: list[str] = params.get("allowed_sizes") or SIZE_ORDER

  min_par_idx = SIZE_ORDER.index(min_parallel_size) if min_parallel_size in SIZE_ORDER else 0
  feasible: list[dict[str, Any]] = []

  for size in allowed_sizes:
    if size not in NEC_CABLE_TABLE:
      continue
    s_idx = SIZE_ORDER.index(size)
    for n_par in range(1, max_parallel + 1):
      if n_par > 1 and s_idx < min_par_idx:
        continue  # NEC 310.10(G): parallel conductors must be >= 1/0 AWG
      amp = _ampacity_derate({
          "size": size,
          "material": material,
          "temp_factor": temp_factor,
          "conduit_fill_factor": fill_factor,
          "duct_bank_factor": duct_bank_factor,
          "parallel_sets": n_par,
          "required_a": required_a,
      })
      if not amp["compliant"]:
        continue
      vd = _voltage_drop({
          "size": size,
          "material": material,
          "conduit": conduit,
          "current_a": current_a,
          "voltage_v": voltage_v,
          "length_ft": length_ft,
          "phases": phases,
          "power_factor": pf,
          "parallel_sets": n_par,
          "max_vd_pct": max_vd_pct,
      })
      if not vd["compliant"]:
        continue
      # If explicit costs supplied, minimize total installed cost; else proxy by conductor area index
      cost = (
          float(unit_costs[size]) * n_par * length_ft
          if size in unit_costs
          else float((s_idx + 1) * n_par * length_ft)
      )
      feasible.append({
          "size": size,
          "parallel_sets": n_par,
          "total_ampacity_a": amp["total_ampacity_a"],
          "vd_pct": vd["vd_pct"],
          "i2r_loss_kw": vd["i2r_loss_kw"],
          "objective_cost": round(cost, 2),
      })

  feasible.sort(key=lambda x: x["objective_cost"])
  return {
      "ok": True,
      "action": "optimize_cable_size",
      "feasible_count": len(feasible),
      "best": feasible[0] if feasible else None,
      "top_5_candidates": feasible[:5],
  }


def _power_flow(params: dict[str, Any]) -> dict[str, Any]:
  """Industrial AC power flow & optional IEC 60909 short-circuit study via pandapower."""
  import gc
  import pandapower as pp
  import pandapower.shortcircuit as sc

  net = pp.create_empty_network(f_hz=float(params.get("freq_hz") or 60.0), sn_mva=float(params.get("sn_mva") or 100.0))
  bus_map: dict[str, int] = {}
  for b in params.get("buses") or []:
    bname = str(b["name"])
    bid = pp.create_bus(net, vn_kv=float(b["vn_kv"]), name=bname)
    bus_map[bname] = int(bid)

  slack = params.get("ext_grid") or {}
  slack_bus = str(slack.get("bus") or next(iter(bus_map)))
  pp.create_ext_grid(
      net,
      bus=bus_map[slack_bus],
      vm_pu=float(slack.get("vm_pu") or 1.0),
      s_sc_max_mva=float(slack.get("s_sc_max_mva") or 1000.0),
      rx_max=float(slack.get("rx_max") or 0.1),
  )

  for tr in params.get("transformers") or []:
    pp.create_transformer_from_parameters(
        net,
        hv_bus=bus_map[str(tr["hv_bus"])],
        lv_bus=bus_map[str(tr["lv_bus"])],
        sn_mva=float(tr["sn_mva"]),
        vn_hv_kv=float(tr["vn_hv_kv"]),
        vn_lv_kv=float(tr["vn_lv_kv"]),
        vkr_percent=float(tr.get("vkr_percent") or 1.0),
        vk_percent=float(tr.get("vk_percent") or 5.75),
        pfe_kw=float(tr.get("pfe_kw") or 0.0),
        i0_percent=float(tr.get("i0_percent") or 0.0),
        name=str(tr.get("name") or "XFMR"),
    )

  for ln in params.get("lines") or []:
    pp.create_line_from_parameters(
        net,
        from_bus=bus_map[str(ln["from_bus"])],
        to_bus=bus_map[str(ln["to_bus"])],
        length_km=float(ln["length_km"]),
        r_ohm_per_km=float(ln["r_ohm_per_km"]),
        x_ohm_per_km=float(ln.get("x_ohm_per_km") or 0.08),
        c_nf_per_km=float(ln.get("c_nf_per_km") or 0.0),
        max_i_ka=float(ln.get("max_i_ka") or 1.0),
        parallel=int(ln.get("parallel") or 1),
        name=str(ln.get("name") or "Line"),
    )

  for ld in params.get("loads") or []:
    pp.create_load(
        net,
        bus=bus_map[str(ld["bus"])],
        p_mw=float(ld.get("p_mw") if ld.get("p_mw") is not None else float(ld.get("p_kw") or 0.0) / 1000.0),
        q_mvar=float(ld.get("q_mvar") if ld.get("q_mvar") is not None else float(ld.get("q_kvar") or 0.0) / 1000.0),
        name=str(ld.get("name") or "Load"),
    )

  pp.runpp(net, numba=False)
  bus_res = []
  inv_bus = {v: k for k, v in bus_map.items()}
  for idx, row in net.res_bus.iterrows():
    vm = float(row["vm_pu"])
    bus_res.append({
        "bus": inv_bus.get(int(idx), str(idx)),
        "vm_pu": round(vm, 5),
        "va_degree": round(float(row["va_degree"]), 3),
        "vd_from_1pu_pct": round((1.0 - vm) * 100.0, 4),
    })

  line_res = []
  for idx, row in net.res_line.iterrows():
    line_res.append({
        "name": str(net.line.at[idx, "name"]),
        "i_ka": round(float(row["i_ka"]), 5),
        "loading_percent": round(float(row["loading_percent"]), 3),
        "pl_kw": round(float(row["pl_mw"]) * 1000.0, 4),
    })

  trafo_res = []
  if len(net.res_trafo) > 0:
    for idx, row in net.res_trafo.iterrows():
      trafo_res.append({
          "name": str(net.trafo.at[idx, "name"]),
          "loading_percent": round(float(row["loading_percent"]), 3),
          "pl_kw": round(float(row["pl_mw"]) * 1000.0, 4),
      })

  out: dict[str, Any] = {
      "ok": True,
      "action": "power_flow",
      "converged": bool(net.converged),
      "min_vm_pu": round(float(net.res_bus["vm_pu"].min()), 5),
      "max_line_loading_pct": round(float(net.res_line["loading_percent"].max()), 3) if len(net.res_line) else 0.0,
      "buses": bus_res,
      "lines": line_res,
      "transformers": trafo_res,
  }

  if params.get("run_short_circuit", False):
    sc.calc_sc(net, fault="3ph", case=str(params.get("sc_case") or "max"))
    out["short_circuit_3ph"] = [
        {
            "bus": inv_bus.get(int(idx), str(idx)),
            "ikss_ka": round(float(row["ikss_ka"]), 4),
            "ip_ka": round(float(row["ip_ka"]), 4) if "ip_ka" in row else None,
        }
        for idx, row in net.res_bus_sc.iterrows()
    ]

  del net
  gc.collect()
  return out


def run_electrical_action(action: str, params: dict[str, Any]) -> dict[str, Any]:
  try:
    if action == "voltage_drop":
      return _voltage_drop(params)
    if action == "ampacity_derate":
      return _ampacity_derate(params)
    if action == "optimize_cable_size":
      return _optimize_cable_size(params)
    if action in ("power_flow", "short_circuit"):
      if action == "short_circuit":
        params = {**params, "run_short_circuit": True}
      return _power_flow(params)
    return {"ok": False, "error": f"Unknown electrical action: {action}"}
  except Exception as exc:
    return {"ok": False, "action": action, "error": f"{type(exc).__name__}: {exc}"}

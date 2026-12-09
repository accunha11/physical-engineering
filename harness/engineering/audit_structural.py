"""Deterministic Structural, Geotechnical, and Hydraulic engineering verification.

Pure math + SciPy verification engine covering high-value PLE Structural,
Civil, and Mechanical piping/hydraulics calculations (zero extra packages):
- `beam_check`: Simply-supported, cantilever, or fixed-fixed beam V/M/delta + DCR
- `diaphragm_shear`: Diaphragm unit shear flow, chord force, collector load & DCR
- `footing_settlement`: Terzaghi/Meyerhof bearing capacity + elastic + multi-layer
  1D Terzaghi primary consolidation settlement (exact NC, OC, and OC->NC regimes)
- `open_channel_flow`: Manning's equation (forward Q & inverse normal depth via
  brentq), critical depth, Froude number, plus broad-crested/ogee spillway weir
- `pipe_hydraulics`: Colebrook-White Darcy-Weisbach & Hazen-Williams headloss,
  Reynolds number, velocity, minor losses, TDH, and pump kW/HP
"""

from __future__ import annotations

import math
from typing import Any

from scipy.optimize import brentq


def _beam_check(params: dict[str, Any]) -> dict[str, Any]:
  """Exact Euler-Bernoulli beam shear, moment, deflection, and optional DCR."""
  support = str(params.get("support") or "simply_supported").strip().lower()
  L = float(params["span_m"])
  w = float(params.get("udl_kn_per_m") or 0.0)  # kN/m
  P = float(params.get("point_load_kn") or 0.0)  # kN (at midspan or tip)
  E_gpa = float(params.get("E_gpa") or 200.0)
  I_cm4 = float(params.get("I_cm4") or 0.0)
  EI_kn_m2 = float(params.get("EI_kn_m2") or 0.0)
  if EI_kn_m2 <= 0 and I_cm4 > 0:
    # E [GPa = 1e6 kN/m^2] * I [cm^4 * 1e-8 m^4/cm^4] = E * I * 1e-2 kN*m^2
    EI_kn_m2 = E_gpa * I_cm4 * 1e-2

  if L <= 0:
    return {"ok": False, "error": "span_m must be > 0"}

  if support in ("simply_supported", "simple", "pin_roller"):
    V_max = 0.5 * w * L + 0.5 * P
    M_max = (w * L**2) / 8.0 + (P * L) / 4.0
    delta_m = (
        ((5.0 * w * L**4) / (384.0 * EI_kn_m2) + (P * L**3) / (48.0 * EI_kn_m2))
        if EI_kn_m2 > 0
        else None
    )
  elif support in ("cantilever", "fixed_free"):
    V_max = w * L + P
    M_max = 0.5 * w * L**2 + P * L
    delta_m = (
        ((w * L**4) / (8.0 * EI_kn_m2) + (P * L**3) / (3.0 * EI_kn_m2))
        if EI_kn_m2 > 0
        else None
    )
  elif support in ("fixed_fixed", "fixed"):
    V_max = 0.5 * w * L + 0.5 * P
    M_max = (w * L**2) / 12.0 + (P * L) / 8.0
    delta_m = (
        ((w * L**4) / (384.0 * EI_kn_m2) + (P * L**3) / (192.0 * EI_kn_m2))
        if EI_kn_m2 > 0
        else None
    )
  else:
    return {"ok": False, "error": f"Unsupported support type '{support}'"}

  out: dict[str, Any] = {
      "ok": True,
      "support": support,
      "span_m": L,
      "V_max_kn": round(V_max, 4),
      "M_max_kn_m": round(M_max, 4),
  }
  if delta_m is not None:
    out["delta_max_mm"] = round(delta_m * 1000.0, 4)
    out["span_over_delta"] = round(L / delta_m, 1) if delta_m > 1e-12 else None
  if params.get("M_cap_kn_m"):
    out["moment_dcr"] = round(M_max / float(params["M_cap_kn_m"]), 4)
  if params.get("V_cap_kn"):
    out["shear_dcr"] = round(V_max / float(params["V_cap_kn"]), 4)
  if params.get("delta_limit_ratio") and delta_m is not None:
    lim_mm = (L / float(params["delta_limit_ratio"])) * 1000.0
    out["deflection_limit_mm"] = round(lim_mm, 4)
    out["deflection_dcr"] = round((delta_m * 1000.0) / lim_mm, 4) if lim_mm > 0 else None
  return out


def _diaphragm_shear(params: dict[str, Any]) -> dict[str, Any]:
  """Diaphragm unit shear, chord force, collector load, and capacity DCR (consistent units)."""
  span = float(params["diaphragm_span"])  # L (ft or m)
  depth = float(params["diaphragm_depth"])  # D (ft or m)
  w = float(params.get("uniform_lateral_load") or 0.0)  # plf or kN/m
  V_total = float(params.get("total_shear_V") or (w * span))
  if span <= 0 or depth <= 0:
    return {"ok": False, "error": "diaphragm_span and diaphragm_depth must be > 0"}
  if w == 0.0 and V_total > 0:
    w = V_total / span

  R_end = 0.5 * V_total
  v_unit = R_end / depth
  M_max = (w * span**2) / 8.0
  T_chord = M_max / depth
  aspect_ratio = span / depth

  out: dict[str, Any] = {
      "ok": True,
      "diaphragm_span": span,
      "diaphragm_depth": depth,
      "aspect_ratio_L_over_D": round(aspect_ratio, 4),
      "total_shear_V": round(V_total, 4),
      "end_reaction_R": round(R_end, 4),
      "unit_shear_v": round(v_unit, 4),
      "max_moment_M": round(M_max, 4),
      "chord_force_T_C": round(T_chord, 4),
  }
  if params.get("shear_wall_length"):
    L_wall = float(params["shear_wall_length"])
    if L_wall > 0:
      v_wall = R_end / L_wall
      collector = v_unit * max(0.0, depth - L_wall)
      out["shear_wall_unit_shear"] = round(v_wall, 4)
      out["collector_drag_force"] = round(collector, 4)
  if params.get("v_allowable"):
    va = float(params["v_allowable"])
    out["diaphragm_shear_dcr"] = round(v_unit / va, 4) if va > 0 else None
    out["diaphragm_pass"] = v_unit <= va
  if params.get("chord_capacity"):
    cc = float(params["chord_capacity"])
    out["chord_dcr"] = round(T_chord / cc, 4) if cc > 0 else None
    out["chord_pass"] = T_chord <= cc
  return out


def _footing_settlement(params: dict[str, Any]) -> dict[str, Any]:
  """Terzaghi/Meyerhof bearing capacity + elastic + multi-layer 1D consolidation settlement."""
  B = float(params.get("B_m") or 1.0)
  L = float(params.get("L_m") or B)
  Df = float(params.get("Df_m") or 0.0)
  q_applied = float(params.get("q_applied_kpa") or 0.0)
  out: dict[str, Any] = {"ok": True, "B_m": B, "L_m": L, "Df_m": Df, "q_applied_kpa": q_applied}

  # Optional bearing capacity (Meyerhof general equation)
  if any(k in params for k in ("c_kpa", "phi_deg", "gamma_kn_m3")):
    c = float(params.get("c_kpa") or 0.0)
    phi_deg = float(params.get("phi_deg") or 0.0)
    gamma = float(params.get("gamma_kn_m3") or 18.0)
    gamma_above = float(params.get("gamma_above_kn_m3") or gamma)
    phi = math.radians(phi_deg)
    if phi_deg < 1e-6:
      Nc, Nq, Ngamma = 5.14, 1.0, 0.0
    else:
      Nq = math.exp(math.pi * math.tan(phi)) * (math.tan(math.radians(45.0 + phi_deg / 2.0)) ** 2)
      Nc = (Nq - 1.0) / math.tan(phi)
      Ngamma = 2.0 * (Nq + 1.0) * math.tan(phi)  # Vesic standard
    sc = 1.0 + (B / L) * (Nq / Nc) if Nc > 0 else 1.0
    sq = 1.0 + (B / L) * math.tan(phi)
    sg = max(0.6, 1.0 - 0.4 * (B / L))
    q_overburden = gamma_above * Df
    q_ult = c * Nc * sc + q_overburden * Nq * sq + 0.5 * gamma * B * Ngamma * sg
    fs = q_ult / q_applied if q_applied > 0 else None
    out["bearing"] = {
        "Nc": round(Nc, 3),
        "Nq": round(Nq, 3),
        "Ngamma": round(Ngamma, 3),
        "q_ult_kpa": round(q_ult, 3),
        "q_allowable_FS3_kpa": round(q_ult / 3.0, 3),
        "factor_of_safety": round(fs, 3) if fs is not None else None,
    }

  # Optional elastic immediate settlement
  s_elastic_mm = 0.0
  if params.get("Es_kpa"):
    Es = float(params["Es_kpa"])
    nu = float(params.get("nu") or 0.3)
    Ip = float(params.get("influence_factor_Ip") or 1.12)  # rigid square approx
    q_net = float(params.get("q_net_kpa") or q_applied)
    if Es > 0:
      s_elastic_mm = (q_net * B * (1.0 - nu**2) / Es) * Ip * 1000.0
      out["elastic_settlement_mm"] = round(s_elastic_mm, 3)

  # Multi-layer 1D Terzaghi primary consolidation settlement
  layers = params.get("consolidation_layers") or []
  layer_results: list[dict[str, Any]] = []
  s_cons_mm = 0.0
  for idx, lay in enumerate(layers):
    H = float(lay["thickness_m"])
    e0 = float(lay["e0"])
    Cc = float(lay["Cc"])
    Cr = float(lay.get("Cr") if lay.get("Cr") is not None else Cc * 0.15)
    sig0 = float(lay["sigma_v0_eff_kpa"])
    dsig = float(lay["delta_sigma_kpa"])
    pc = lay.get("pc_eff_kpa")
    ocr = lay.get("ocr")
    if pc is None:
      pc_val = sig0 * float(ocr) if ocr is not None else sig0
    else:
      pc_val = float(pc)

    sig_f = sig0 + dsig
    if sig0 <= 0 or sig_f <= sig0 or H <= 0:
      s_m = 0.0
      regime = "zero_or_unloading"
    elif pc_val <= sig0 + 1e-6:
      # Normally consolidated (NC)
      s_m = (Cc * H / (1.0 + e0)) * math.log10(sig_f / sig0)
      regime = "NC"
    elif sig_f <= pc_val:
      # Purely overconsolidated (OC)
      s_m = (Cr * H / (1.0 + e0)) * math.log10(sig_f / sig0)
      regime = "OC_recompression"
    else:
      # OC -> NC crossover
      s_m = (
          (Cr * H / (1.0 + e0)) * math.log10(pc_val / sig0)
          + (Cc * H / (1.0 + e0)) * math.log10(sig_f / pc_val)
      )
      regime = "OC_to_NC_crossover"

    s_mm = s_m * 1000.0
    s_cons_mm += s_mm
    layer_results.append({
        "layer": lay.get("name") or f"L{idx + 1}",
        "regime": regime,
        "sigma_v0_kpa": round(sig0, 3),
        "pc_kpa": round(pc_val, 3),
        "sigma_final_kpa": round(sig_f, 3),
        "settlement_mm": round(s_mm, 3),
    })

  if layers:
    out["consolidation_layers"] = layer_results
    out["consolidation_settlement_mm"] = round(s_cons_mm, 3)
  out["total_settlement_mm"] = round(s_elastic_mm + s_cons_mm, 3)
  out["total_settlement_in"] = round((s_elastic_mm + s_cons_mm) / 25.4, 4)
  return out


def _open_channel_flow(params: dict[str, Any]) -> dict[str, Any]:
  """Manning's equation (forward Q / inverse normal depth y_n), Froude, & spillway weir."""
  units = str(params.get("units") or "SI").strip().upper()
  k_manning = 1.0 if units == "SI" else 1.486
  g = 9.80665 if units == "SI" else 32.174

  # Optional broad-crested / ogee spillway weir calculation
  if str(params.get("mode") or "").lower() == "weir" or ("weir_C" in params and "weir_L" in params):
    C = float(params["weir_C"])
    Lw = float(params["weir_L"])
    H = float(params["head_H"])
    Q_weir = C * Lw * (max(0.0, H) ** 1.5)
    return {
        "ok": True,
        "mode": "weir",
        "units": units,
        "weir_C": C,
        "weir_L": Lw,
        "head_H": H,
        "discharge_Q": round(Q_weir, 5),
        "discharge_unit": "m3/s" if units == "SI" else "cfs",
    }

  shape = str(params.get("shape") or "trapezoidal").strip().lower()
  n = float(params["manning_n"])
  S = float(params["slope"])
  if n <= 0 or S <= 0:
    return {"ok": False, "error": "manning_n and slope must be > 0"}

  b = float(params.get("bottom_width") or 0.0)
  z = float(params.get("side_slope_z") or 0.0)  # horizontal:1 vertical
  D = float(params.get("diameter") or 0.0)

  def section_props(y: float) -> tuple[float, float, float]:
    """Returns (area A, wetted perimeter P, top width T)."""
    if shape == "circular":
      if D <= 0:
        raise ValueError("diameter must be > 0 for circular section")
      y_c = max(1e-6, min(D - 1e-6, y))
      r = 0.5 * D
      theta = 2.0 * math.acos(max(-1.0, min(1.0, (r - y_c) / r)))
      A = 0.5 * r * r * (theta - math.sin(theta))
      P = r * theta
      T = D * math.sin(theta / 2.0)
      return A, P, max(1e-6, T)
    # Rectangular (z=0) or trapezoidal
    A = (b + z * y) * y
    P = b + 2.0 * y * math.sqrt(1.0 + z * z)
    T = b + 2.0 * z * y
    return A, P, max(1e-6, T)

  def q_of_y(y: float) -> float:
    A, P, _ = section_props(y)
    R = A / P
    return (k_manning / n) * A * (R ** (2.0 / 3.0)) * math.sqrt(S)

  if params.get("depth_y") is not None:
    y_n = float(params["depth_y"])
    Q = q_of_y(y_n)
  elif params.get("target_Q") is not None:
    Q_target = float(params["target_Q"])
    hi = D * 0.938 if shape == "circular" else 50.0
    if shape == "circular" and q_of_y(hi) < Q_target:
      return {"ok": False, "error": f"target_Q={Q_target} exceeds full-pipe max capacity {q_of_y(hi):.4f}"}
    y_n = float(brentq(lambda yy: q_of_y(yy) - Q_target, 1e-5, hi, xtol=1e-7))
    Q = Q_target
  else:
    return {"ok": False, "error": "Provide either depth_y (forward) or target_Q (inverse normal depth)"}

  A, P, T = section_props(y_n)
  R = A / P
  V = Q / A if A > 0 else 0.0
  D_hyd = A / T
  Fr = V / math.sqrt(g * D_hyd) if D_hyd > 0 else 0.0

  # Critical depth where Q^2 * T / (g * A^3) == 1
  y_crit = None
  try:
    hi_c = D * 0.99 if shape == "circular" else max(50.0, y_n * 4.0)
    def f_crit(yy: float) -> float:
      Ac, _, Tc = section_props(yy)
      return (Q * Q * Tc) / (g * (Ac**3)) - 1.0
    if f_crit(1e-4) * f_crit(hi_c) < 0:
      y_crit = float(brentq(f_crit, 1e-4, hi_c, xtol=1e-7))
  except Exception:
    pass

  return {
      "ok": True,
      "units": units,
      "shape": shape,
      "normal_depth_y": round(y_n, 5),
      "critical_depth_yc": round(y_crit, 5) if y_crit is not None else None,
      "discharge_Q": round(Q, 5),
      "area_A": round(A, 5),
      "wetted_perimeter_P": round(P, 5),
      "hydraulic_radius_R": round(R, 5),
      "velocity_V": round(V, 5),
      "froude_number": round(Fr, 4),
      "regime": "subcritical" if Fr < 1.0 else ("critical" if abs(Fr - 1.0) < 1e-3 else "supercritical"),
  }


def _pipe_hydraulics(params: dict[str, Any]) -> dict[str, Any]:
  """Colebrook-White Darcy-Weisbach & Hazen-Williams headloss, TDH, and pump power."""
  D = float(params["diameter_m"])
  L = float(params["length_m"])
  if D <= 0 or L < 0:
    return {"ok": False, "error": "diameter_m must be > 0 and length_m >= 0"}

  if params.get("flow_m3_s") is not None:
    Q = float(params["flow_m3_s"])
  elif params.get("flow_gpm") is not None:
    Q = float(params["flow_gpm"]) * 6.30901964e-5
  elif params.get("flow_lps") is not None:
    Q = float(params["flow_lps"]) * 1e-3
  else:
    return {"ok": False, "error": "Provide flow_m3_s, flow_lps, or flow_gpm"}

  A = math.pi * (D**2) / 4.0
  V = Q / A
  rho = float(params.get("rho_kg_m3") or 998.2)
  nu = float(params.get("nu_m2_s") or 1.004e-6)  # water at 20 C
  eps = float(params.get("roughness_mm") or 0.045) * 1e-3  # commercial steel default
  g = 9.80665
  Re = (V * D) / nu if nu > 0 else 0.0

  # Exact Colebrook-White friction factor via brentq (or laminar 64/Re)
  if Re < 1e-6:
    f = 0.0
  elif Re < 2300.0:
    f = 64.0 / Re
  else:
    rel_rough = eps / D
    def colebrook(ff: float) -> float:
      return 1.0 / math.sqrt(ff) + 2.0 * math.log10(rel_rough / 3.7 + 2.51 / (Re * math.sqrt(ff)))
    f = float(brentq(colebrook, 1e-5, 0.25, xtol=1e-9))

  hf_dw = f * (L / D) * (V * V / (2.0 * g))
  K_minor = float(params.get("sum_K_minor") or 0.0)
  hm = K_minor * (V * V / (2.0 * g))
  dz = float(params.get("static_head_m") or 0.0)
  tdh_dw = hf_dw + hm + dz
  dp_dw_kpa = rho * g * (hf_dw + hm) / 1000.0

  # Hazen-Williams cross-check (SI: hf = 10.67 * L * Q^1.852 / (C^1.852 * D^4.8704))
  C_hw = float(params.get("hazen_williams_C") or 130.0)
  hf_hw = 10.67 * L * (abs(Q) ** 1.852) / ((C_hw**1.852) * (D**4.8704)) if C_hw > 0 else None

  eta_pump = float(params.get("pump_efficiency") or 0.78)
  eta_motor = float(params.get("motor_efficiency") or 0.93)
  hyd_kw = (rho * g * Q * max(0.0, tdh_dw)) / 1000.0
  shaft_kw = hyd_kw / eta_pump if eta_pump > 0 else None
  elec_kw = shaft_kw / eta_motor if shaft_kw is not None and eta_motor > 0 else None

  return {
      "ok": True,
      "diameter_m": D,
      "length_m": L,
      "flow_m3_s": round(Q, 6),
      "flow_gpm": round(Q / 6.30901964e-5, 2),
      "velocity_m_s": round(V, 4),
      "velocity_ft_s": round(V * 3.28084, 4),
      "reynolds_number": round(Re, 1),
      "darcy_friction_f": round(f, 6),
      "friction_headloss_dw_m": round(hf_dw, 4),
      "minor_headloss_m": round(hm, 4),
      "pressure_drop_dw_kpa": round(dp_dw_kpa, 3),
      "hazen_williams_C": C_hw,
      "friction_headloss_hw_m": round(hf_hw, 4) if hf_hw is not None else None,
      "total_dynamic_head_m": round(tdh_dw, 4),
      "hydraulic_power_kw": round(hyd_kw, 4),
      "pump_shaft_kw": round(shaft_kw, 4) if shaft_kw is not None else None,
      "pump_electrical_kw": round(elec_kw, 4) if elec_kw is not None else None,
      "pump_shaft_hp": round(shaft_kw / 0.7457, 3) if shaft_kw is not None else None,
  }


def _frame_fea(params: dict[str, Any]) -> dict[str, Any]:
  """2D Structural frame/truss/continuous-beam finite-element analysis via anastruct."""
  import gc
  from anastruct import SystemElements

  ea_def = float(params.get("default_EA_kn") or 1.5e6)
  ei_def = float(params.get("default_EI_kn_m2") or 5.0e4)
  ss = SystemElements(EA=ea_def, EI=ei_def)

  for el in params.get("elements") or []:
    p0 = [float(el["start"][0]), float(el["start"][1])]
    p1 = [float(el["end"][0]), float(el["end"][1])]
    ea = float(el.get("EA_kn") or ea_def)
    ei = float(el.get("EI_kn_m2") or ei_def)
    if el.get("truss", False):
      ss.add_truss_element(location=[p0, p1], EA=ea)
    else:
      ss.add_element(location=[p0, p1], EA=ea, EI=ei)

  for sup in params.get("supports") or []:
    nid = ss.find_node_id([float(sup["xy"][0]), float(sup["xy"][1])])
    if nid is None:
      return {"ok": False, "error": f"Support node not found at {sup['xy']}"}
    stype = str(sup.get("type") or "hinged").strip().lower()
    if stype in ("fixed", "clamped"):
      ss.add_support_fixed(node_id=nid)
    elif stype in ("roller", "roller_x"):
      ss.add_support_roll(node_id=nid, direction=2)
    elif stype == "roller_y":
      ss.add_support_roll(node_id=nid, direction=1)
    else:
      ss.add_support_hinged(node_id=nid)

  for pl in params.get("point_loads") or []:
    nid = ss.find_node_id([float(pl["xy"][0]), float(pl["xy"][1])])
    if nid is None:
      return {"ok": False, "error": f"Point load node not found at {pl['xy']}"}
    ss.point_load(node_id=nid, Fx=float(pl.get("Fx_kn") or 0.0), Fy=float(pl.get("Fy_kn") or 0.0))

  for ql in params.get("q_loads") or []:
    ss.q_load(
        q=float(ql["q_kn_per_m"]),
        element_id=int(ql["element_id"]),
        direction=str(ql.get("direction") or "element"),
    )

  ss.solve()
  elem_res = []
  max_M = 0.0
  max_V = 0.0
  max_N = 0.0
  max_defl_mm = 0.0
  for eid, el_obj in ss.element_map.items():
    er = ss.get_element_results(element_id=int(eid))
    em = max(abs(float(er.get("Mmin") or 0.0)), abs(float(er.get("Mmax") or 0.0)))
    ev = max(abs(float(er.get("Qmin") or 0.0)), abs(float(er.get("Qmax") or 0.0)))
    en = max(abs(float(er.get("Nmin") or 0.0)), abs(float(er.get("Nmax") or 0.0)))
    ed = max(abs(float(er.get("wmin") or 0.0)), abs(float(er.get("wmax") or 0.0))) * 1000.0
    max_M, max_V, max_N = max(max_M, em), max(max_V, ev), max(max_N, en)
    max_defl_mm = max(max_defl_mm, ed)
    elem_res.append({
        "element_id": int(eid),
        "length_m": round(float(er.get("length") or el_obj.l), 4),
        "max_abs_M_kn_m": round(em, 4),
        "max_abs_V_kn": round(ev, 4),
        "max_abs_N_kn": round(en, 4),
        "max_deflection_mm": round(ed, 4),
    })

  node_res = []
  max_disp_mm = 0.0
  for nid, node in ss.node_map.items():
    nr = ss.get_node_results_system(node_id=int(nid))
    ux = float(nr.get("ux") or 0.0)
    uy = float(nr.get("uy") or 0.0)
    disp_mm = math.hypot(ux, uy) * 1000.0
    max_disp_mm = max(max_disp_mm, disp_mm)
    node_res.append({
        "node_id": int(nid),
        "xy": [round(float(node.vertex.x), 4), round(float(node.vertex.y), 4)],
        "ux_mm": round(ux * 1000.0, 4),
        "uy_mm": round(uy * 1000.0, 4),
        "Fx_react_kn": round(float(nr.get("Fx") or 0.0), 4),
        "Fy_react_kn": round(float(nr.get("Fy") or 0.0), 4),
        "Tz_react_kn_m": round(float(nr.get("Tz") or 0.0), 4),
    })

  del ss
  gc.collect()
  return {
      "ok": True,
      "action": "frame_fea",
      "max_abs_M_kn_m": round(max_M, 4),
      "max_abs_V_kn": round(max_V, 4),
      "max_abs_N_kn": round(max_N, 4),
      "max_element_deflection_mm": round(max_defl_mm, 4),
      "max_nodal_displacement_mm": round(max_disp_mm, 4),
      "elements": elem_res,
      "nodes": node_res,
  }


def _pipe_network(params: dict[str, Any]) -> dict[str, Any]:
  """Pressurized multi-node pipe network hydraulic solver via WNTR (EPANET)."""
  import gc
  import wntr

  wn = wntr.network.WaterNetworkModel()
  wn.options.hydraulic.headloss = str(params.get("headloss") or "H-W")  # H-W or D-W
  wn.options.time.duration = 0

  for res in params.get("reservoirs") or []:
    wn.add_reservoir(str(res["name"]), base_head=float(res["head_m"]))

  for j in params.get("junctions") or []:
    dem = float(j.get("demand_m3_s") if j.get("demand_m3_s") is not None else float(j.get("demand_lps") or 0.0) * 1e-3)
    wn.add_junction(str(j["name"]), base_demand=dem, elevation=float(j.get("elevation_m") or 0.0))

  for p in params.get("pipes") or []:
    wn.add_pipe(
        str(p["name"]),
        str(p["start_node"]),
        str(p["end_node"]),
        length=float(p["length_m"]),
        diameter=float(p["diameter_m"]),
        roughness=float(p.get("roughness") or 130.0),
        minor_loss=float(p.get("minor_loss_K") or 0.0),
    )

  for pm in params.get("pumps") or []:
    if pm.get("power_kw") is not None:
      wn.add_pump(
          str(pm["name"]),
          str(pm["start_node"]),
          str(pm["end_node"]),
          pump_type="POWER",
          pump_parameter=float(pm["power_kw"]) * 1000.0,
      )
    elif pm.get("curve_points"):
      cname = f"C_{pm['name']}"
      wn.add_curve(cname, "HEAD", [(float(q), float(h)) for q, h in pm["curve_points"]])
      wn.add_pump(str(pm["name"]), str(pm["start_node"]), str(pm["end_node"]), pump_type="HEAD", pump_parameter=cname)

  sim = wntr.sim.WNTRSimulator(wn)
  results = sim.run_sim()
  press = results.node["pressure"].iloc[0]
  head = results.node["head"].iloc[0]
  flow = results.link["flowrate"].iloc[0]
  vel = results.link["velocity"].iloc[0]

  nodes_out = {
      str(n): {"head_m": round(float(head[n]), 4), "pressure_m": round(float(press[n]), 4)}
      for n in press.index
  }
  links_out = {
      str(l): {"flow_lps": round(float(flow[l]) * 1000.0, 4), "velocity_m_s": round(float(vel[l]), 4)}
      for l in flow.index
  }
  min_p = min(float(press[n]) for n in wn.junction_name_list) if wn.junction_name_list else 0.0
  max_v = max(abs(float(vel[l])) for l in wn.pipe_name_list) if wn.pipe_name_list else 0.0

  del wn, results
  gc.collect()
  return {
      "ok": True,
      "action": "pipe_network",
      "headloss_formula": str(params.get("headloss") or "H-W"),
      "min_junction_pressure_m": round(min_p, 4),
      "max_pipe_velocity_m_s": round(max_v, 4),
      "nodes": nodes_out,
      "links": links_out,
  }


def run_structural_action(action: str, params: dict[str, Any]) -> dict[str, Any]:
  """Dispatcher for deterministic structural, geotechnical, and hydraulic calculations."""
  act = action.strip().lower()
  try:
    if act == "beam_check":
      return _beam_check(params)
    if act == "diaphragm_shear":
      return _diaphragm_shear(params)
    if act == "footing_settlement":
      return _footing_settlement(params)
    if act == "open_channel_flow":
      return _open_channel_flow(params)
    if act == "pipe_hydraulics":
      return _pipe_hydraulics(params)
    if act == "frame_fea":
      return _frame_fea(params)
    if act == "pipe_network":
      return _pipe_network(params)
    return {
        "ok": False,
        "error": (
            f"Unknown structural/civil action '{action}'. "
            "Valid: beam_check, diaphragm_shear, footing_settlement, open_channel_flow, "
            "pipe_hydraulics, frame_fea, pipe_network."
        ),
    }
  except Exception as exc:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

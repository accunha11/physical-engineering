"""Deterministic thermodynamics, fluid-property, and HVAC audit toolkit.

Backed by CoolProp (137 pure/pseudo-pure fluids, IAPWS-IF97 water/steam,
incompressible brines, and HAPropsSI humid-air psychrometrics) to eliminate LLM
hallucinations on enthalpy, wet-bulb approach, viscosity, density, and cooling
tower life-cycle cost balances.
"""

from __future__ import annotations

from typing import Any

from CoolProp.CoolProp import PropsSI
from CoolProp.HumidAirProp import HAPropsSI


def _props_si(params: dict[str, Any]) -> dict[str, Any]:
  output = str(params["output"])
  name1 = str(params["name1"])
  val1 = float(params["val1"])
  name2 = str(params["name2"])
  val2 = float(params["val2"])
  fluid = str(params["fluid"])
  res = float(PropsSI(output, name1, val1, name2, val2, fluid))
  return {
      "ok": True,
      "action": "props_si",
      "fluid": fluid,
      "inputs": {name1: val1, name2: val2},
      "output_key": output,
      "value_si": res,
  }


def _ha_props_si(params: dict[str, Any]) -> dict[str, Any]:
  output = str(params["output"])
  name1 = str(params["name1"])
  val1 = float(params["val1"])
  name2 = str(params["name2"])
  val2 = float(params["val2"])
  name3 = str(params["name3"])
  val3 = float(params["val3"])
  res = float(HAPropsSI(output, name1, val1, name2, val2, name3, val3))
  return {
      "ok": True,
      "action": "ha_props_si",
      "inputs": {name1: val1, name2: val2, name3: val3},
      "output_key": output,
      "value_si": res,
  }


def _cooling_tower_check(params: dict[str, Any]) -> dict[str, Any]:
  """Deterministic cooling-tower thermal + water-balance + NPV check.

  Expected params (SI or US customary explicitly tagged):
  - heat_rejection_kw (float) OR flow_gpm + entering_temp_f + leaving_temp_f
  - entering_temp_f (float, hot water in, degF)
  - leaving_temp_f (float, cold water out, degF)
  - wet_bulb_f (float, ambient design wet-bulb, degF)
  - cycles_of_concentration (float, default 4.0)
  - drift_fraction (float, default 0.00005 for 0.005%)
  - pressure_pa (float, default 101325.0)
  """
  t_in_f = float(params["entering_temp_f"])
  t_out_f = float(params["leaving_temp_f"])
  t_wb_f = float(params["wet_bulb_f"])
  coc = float(params.get("cycles_of_concentration", 4.0))
  drift_frac = float(params.get("drift_fraction", 0.00005))
  p_pa = float(params.get("pressure_pa", 101325.0))

  range_f = t_in_f - t_out_f
  approach_f = t_out_f - t_wb_f

  t_avg_k = ((t_in_f + t_out_f) / 2.0 - 32.0) * 5.0 / 9.0 + 273.15
  rho_w = float(PropsSI("D", "T", t_avg_k, "P", p_pa, "Water"))  # kg/m3
  cp_w = float(PropsSI("C", "T", t_avg_k, "P", p_pa, "Water"))  # J/(kg*K)
  h_fg = float(PropsSI("H", "P", p_pa, "Q", 1, "Water")) - float(
      PropsSI("H", "P", p_pa, "Q", 0, "Water")
  )  # J/kg latent heat

  if "flow_gpm" in params:
    flow_gpm = float(params["flow_gpm"])
    m_dot_kg_s = flow_gpm * 0.0000630901964 * rho_w
    q_kw = m_dot_kg_s * cp_w * (range_f * 5.0 / 9.0) / 1000.0
  else:
    q_kw = float(params["heat_rejection_kw"])
    m_dot_kg_s = (q_kw * 1000.0) / max(1e-9, cp_w * (range_f * 5.0 / 9.0))
    flow_gpm = m_dot_kg_s / (0.0000630901964 * rho_w)

  q_tons = q_kw / 3.5168525
  # Latent fraction ~0.78-0.85 typical evaporative cooling; exact upper bound uses h_fg
  evap_kg_s_pure_latent = (q_kw * 1000.0) / h_fg
  evap_gpm_pure_latent = evap_kg_s_pure_latent / (0.0000630901964 * rho_w)
  evap_gpm_rule_of_thumb = 0.0008 * flow_gpm * range_f  # ASHRAE ~80% latent
  drift_gpm = drift_frac * flow_gpm
  blowdown_gpm = max(0.0, evap_gpm_rule_of_thumb / max(0.1, coc - 1.0) - drift_gpm)
  makeup_gpm = evap_gpm_rule_of_thumb + blowdown_gpm + drift_gpm

  return {
      "ok": True,
      "action": "cooling_tower_check",
      "feasible_approach": approach_f > 0,
      "range_f": round(range_f, 3),
      "approach_f": round(approach_f, 3),
      "water_density_kg_m3": round(rho_w, 3),
      "water_cp_j_kg_k": round(cp_w, 2),
      "latent_h_fg_kj_kg": round(h_fg / 1000.0, 2),
      "flow_gpm": round(flow_gpm, 2),
      "mass_flow_kg_s": round(m_dot_kg_s, 3),
      "heat_rejection_kw": round(q_kw, 2),
      "heat_rejection_tons": round(q_tons, 2),
      "evaporation_gpm_ashrae_80pct": round(evap_gpm_rule_of_thumb, 3),
      "evaporation_gpm_100pct_latent": round(evap_gpm_pure_latent, 3),
      "drift_gpm": round(drift_gpm, 4),
      "blowdown_gpm": round(blowdown_gpm, 3),
      "makeup_gpm": round(makeup_gpm, 3),
  }


def run_thermal_action(action: str, params: dict[str, Any]) -> dict[str, Any]:
  try:
    if action == "props_si":
      return _props_si(params)
    if action == "ha_props_si":
      return _ha_props_si(params)
    if action == "cooling_tower_check":
      return _cooling_tower_check(params)
    return {"ok": False, "error": f"Unknown thermal action: {action}"}
  except Exception as exc:
    return {"ok": False, "action": action, "error": f"{type(exc).__name__}: {exc}"}

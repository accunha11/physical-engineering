"""Dimensional unit guard and SI/Imperial cross-check utility (Pint-backed)."""

from __future__ import annotations

from typing import Any

import pint

_UREG = pint.UnitRegistry()
# Common physical-engineering aliases
try:
  _UREG.define("cfm = foot**3 / minute")
  _UREG.define("gpm = gallon / minute")
  _UREG.define("cfs = foot**3 / second")
  _UREG.define("kip = 1000 * lbf")
  _UREG.define("ksf = kip / foot**2")
  _UREG.define("psf = lbf / foot**2")
  _UREG.define("plf = lbf / foot")
  _UREG.define("klf = kip / foot")
  _UREG.define("ton_refrigeration = 12000 * Btu / hour")
except Exception:
  pass


def convert_and_check(value: float, from_unit: str, to_unit: str) -> dict[str, Any]:
  """Converts `value` from `from_unit` to `to_unit` and returns base SI form."""
  try:
    q = _UREG.Quantity(float(value), from_unit)
    converted = q.to(to_unit)
    base_si = q.to_base_units()
    return {
        "ok": True,
        "input": f"{value} {from_unit}",
        "converted_value": float(converted.magnitude),
        "converted_unit": str(converted.units),
        "dimensionality": str(q.dimensionality),
        "si_base_value": float(base_si.magnitude),
        "si_base_unit": str(base_si.units),
    }
  except Exception as exc:
    return {
        "ok": False,
        "error": f"{type(exc).__name__}: {exc}",
        "input": f"{value} {from_unit}",
        "target_unit": to_unit,
    }

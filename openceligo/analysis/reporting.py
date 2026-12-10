"""Growth tracking, 4-Parameter Logistic (4PL) curve fitting, and report metrics (Section 9.5)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple
import numpy as np
from scipy.optimize import curve_fit


@dataclass
class GrowthFitResult:
  times_hr: List[float]
  values: List[float]
  a: float
  b: float
  c: float
  d: float
  r_squared: float
  fitted_x: List[float]
  fitted_y: List[float]


def four_param_logistic(x: np.ndarray, a: float, b: float, c: float, d: float) -> np.ndarray:
  """Celigo Growth Tracking equation (Figure 222 p. 156): Y = (a - d) / (1 + (X / c)^b) + d."""
  x_safe = np.maximum(np.asarray(x, dtype=np.float64), 1e-6)
  c_safe = max(1e-6, float(c))
  return (a - d) / (1.0 + (x_safe / c_safe) ** b) + d


def fit_growth_curve(
  timestamps_iso: Sequence[str],
  values: Sequence[float],
) -> GrowthFitResult:
  """Fit 4PL growth curve across longitudinal scan timestamps."""
  t0 = datetime.fromisoformat(timestamps_iso[0])
  times_hr = [max(0.0, (datetime.fromisoformat(ts) - t0).total_seconds() / 3600.0) for ts in timestamps_iso]
  x = np.asarray(times_hr, dtype=np.float64)
  y = np.asarray(values, dtype=np.float64)

  if len(x) < 4 or np.ptp(y) < 1e-6:
    a0, d0 = float(np.min(y)), float(np.max(y))
    c0 = float(np.median(x)) if np.max(x) > 0 else 48.0
    return GrowthFitResult(
      times_hr=times_hr,
      values=list(values),
      a=a0,
      b=1.5,
      c=c0,
      d=d0,
      r_squared=0.0,
      fitted_x=times_hr,
      fitted_y=list(values),
    )

  import warnings
  from scipy.optimize import OptimizeWarning
  p0 = [float(np.min(y)), 2.0, max(1.0, float(np.median(x))), float(np.max(y))]
  try:
    with warnings.catch_warnings():
      warnings.simplefilter("ignore", OptimizeWarning)
      popt, _ = curve_fit(
        four_param_logistic,
        x,
        y,
        p0=p0,
        bounds=([-np.inf, 0.05, 0.01, -np.inf], [np.inf, 20.0, np.max(x) * 5.0 + 10.0, np.inf]),
        maxfev=4000,
      )
    a, b, c, d = [float(v) for v in popt]
  except Exception:
    a, b, c, d = p0

  pred = four_param_logistic(x, a, b, c, d)
  ss_res = float(np.sum((y - pred) ** 2))
  ss_tot = float(np.sum((y - np.mean(y)) ** 2))
  r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-9 else 0.0

  fx = np.linspace(0.0, max(1.0, float(np.max(x))), 60)
  fy = four_param_logistic(fx, a, b, c, d)
  return GrowthFitResult(
    times_hr=times_hr,
    values=[float(v) for v in y],
    a=a,
    b=b,
    c=c,
    d=d,
    r_squared=round(r2, 4),
    fitted_x=[float(v) for v in fx],
    fitted_y=[float(v) for v in fy],
  )

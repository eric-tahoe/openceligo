"""Galvo mirror control, 2D cubic polynomial transforms, and calibration solver."""

from __future__ import annotations

import asyncio
import math
import struct
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, List, Literal, Optional, Sequence, Tuple
import numpy as np

from openceligo.hardware.config import Calibrated2DPolynomialTransform, GalvoConfig
from openceligo.hardware.coordinates import sample_offset_mm_to_galvo_offset_mm
from openceligo.hardware.errors import CeligoError
from openceligo.hardware.protocol import validate_payload_length

if TYPE_CHECKING:
  from openceligo.hardware.instrument import CeligoInstrument

GalvoAxisName = Literal["x", "y"]

_CMD_MOVE_GALVO = 7
_CMD_REQUEST_CONTROLLER_STATUS = 12
_CMD_CALIBRATE_GALVO = 27
_CMD_GET_GALVO_CAL_DATA = 28
_CMD_SET_GALVO_WINDOW = 29

_GALVO_INDEX = {"x": 0, "y": 1}
_DAC_ZERO_VOLTS = 32767.5
_DAC_COUNTS_PER_VOLT = 3276.75

POLYNOMIAL_MONOMIALS: Dict[str, Tuple[int, int]] = {
  "OffsetTerm": (0, 0),
  "LinearXTerm": (1, 0),
  "LinearYTerm": (0, 1),
  "QuadraticXTerm": (2, 0),
  "CrossTerm": (1, 1),
  "QuadraticYTerm": (0, 2),
  "CubicXTerm": (3, 0),
  "CubicYTerm": (0, 3),
  "QuadraticXLinearYTerm": (2, 1),
  "QuadraticYLinearXTerm": (1, 2),
}


@dataclass(frozen=True)
class GalvoControllerStatus:
  x_busy: bool
  y_busy: bool
  x_hardware_voltage: float
  y_hardware_voltage: float
  fire_table_size: int
  points_loaded: int
  fire_table_index: int
  firing_status: int
  capture_armed: bool
  capture_table_size: int


def volts_to_dac_count(volts: float) -> int:
  if not math.isfinite(volts) or not -10.0 <= volts <= 10.0:
    raise ValueError(f"Galvo voltage {volts} out of -10..10 V")
  return round(volts * _DAC_COUNTS_PER_VOLT + _DAC_ZERO_VOLTS)


def dac_count_to_volts(dac_count: int) -> float:
  return (dac_count - _DAC_ZERO_VOLTS) / _DAC_COUNTS_PER_VOLT


def evaluate_polynomial(
  terms: Dict[str, Tuple[float, float]],
  x_in: float,
  y_in: float,
) -> Tuple[float, float]:
  xo = yo = 0.0
  for name, (cx, cy) in terms.items():
    ex, ey = POLYNOMIAL_MONOMIALS[name]
    m = (x_in ** ex) * (y_in ** ey)
    xo += cx * m
    yo += cy * m
  return xo, yo


def fit_2d_cubic_polynomial(
  volts_xy: Sequence[Tuple[float, float]],
  mm_xy: Sequence[Tuple[float, float]],
) -> Calibrated2DPolynomialTransform:
  """Fit forward (volts -> mm) and reverse (mm -> volts) 2D cubic polynomials via least squares.

  Enables full galvo optical calibration on eBay Celigo instruments without vendor XML files.
  """
  if len(volts_xy) < 10 or len(volts_xy) != len(mm_xy):
    raise ValueError("Need at least 10 matching (volt, mm) pairs to fit 2D cubic polynomial")
  term_names = list(POLYNOMIAL_MONOMIALS.keys())

  def design_matrix(pts: Sequence[Tuple[float, float]]) -> np.ndarray:
    rows = []
    for x, y in pts:
      rows.append([(x ** POLYNOMIAL_MONOMIALS[n][0]) * (y ** POLYNOMIAL_MONOMIALS[n][1]) for n in term_names])
    return np.asarray(rows, dtype=np.float64)

  V = np.asarray(volts_xy, dtype=np.float64)
  M = np.asarray(mm_xy, dtype=np.float64)

  Av = design_matrix(volts_xy)
  c_fwd_x, *_ = np.linalg.lstsq(Av, M[:, 0], rcond=None)
  c_fwd_y, *_ = np.linalg.lstsq(Av, M[:, 1], rcond=None)

  Am = design_matrix(mm_xy)
  c_rev_x, *_ = np.linalg.lstsq(Am, V[:, 0], rcond=None)
  c_rev_y, *_ = np.linalg.lstsq(Am, V[:, 1], rcond=None)

  forward = {name: (float(c_fwd_x[i]), float(c_fwd_y[i])) for i, name in enumerate(term_names)}
  reverse = {name: (float(c_rev_x[i]), float(c_rev_y[i])) for i, name in enumerate(term_names)}
  return Calibrated2DPolynomialTransform(forward=forward, reverse=reverse, order=3, successful=True)


def logical_to_hardware_voltage(axis: GalvoAxisName, cfg: GalvoConfig, logical_v: float) -> float:
  lo, hi = sorted((cfg.min_voltage, cfg.max_voltage))
  if not math.isfinite(logical_v) or not lo <= logical_v <= hi:
    raise CeligoError(f"{axis.upper()} galvo {logical_v:.4f} V outside {lo}..{hi} V")
  return -logical_v if cfg.invert_voltage else logical_v


class Galvo:
  def __init__(self, celigo: "CeligoInstrument") -> None:
    self._celigo = celigo

  def _axis_config(self, axis: GalvoAxisName) -> GalvoConfig:
    hw = self._celigo.config.hardware
    cfg = hw.x_galvo if axis == "x" else hw.y_galvo
    if cfg is None or not cfg.enabled:
      raise CeligoError(f"{axis.upper()} galvo not configured")
    return cfg

  async def _initialize(self) -> None:
    hw = self._celigo.config.hardware
    for axis, cfg in (("x", hw.x_galvo), ("y", hw.y_galvo)):
      if cfg and cfg.enabled:
        await self._celigo.send_command(
          _CMD_SET_GALVO_WINDOW,
          struct.pack(">HHH", _GALVO_INDEX[axis], cfg.position_error_window, cfg.velocity_error_window),
        )
        await self.calibrate(axis)
    if hw.x_galvo and hw.x_galvo.enabled:
      await self.home()

  def _center_voltage(self, axis: GalvoAxisName, mag: int, logical_filter: Optional[int]) -> float:
    opt = self._celigo.config.galvo_optical_calibration
    ax = opt.x if axis == "x" else opt.y
    cv = ax.magnifications.get(mag, next(iter(ax.magnifications.values()))).center_voltage
    if logical_filter is not None:
      cv += ax.logical_filter_offsets.get(logical_filter, 0.0)
    return cv

  def voltages_for_offset(self, logical_filter: int, offset_mm: Tuple[float, float] = (0.0, 0.0)) -> Tuple[float, float]:
    dx = dy = 0.0
    if logical_filter in self._celigo.config.galvo_calibrations:
      gx, gy = sample_offset_mm_to_galvo_offset_mm(*offset_mm)
      dx, dy = evaluate_polynomial(self._celigo.config.galvo_calibrations[logical_filter].reverse, gx, gy)
    mag = self._celigo.config.magnification
    return (
      self._center_voltage("x", mag, logical_filter) + dx,
      self._center_voltage("y", mag, logical_filter) + dy,
    )

  async def move_single(
    self,
    axis: GalvoAxisName,
    logical_voltage: float,
    wait_until_settled: bool = True,
    timeout: float = 6.0,
  ) -> float:
    cfg = self._axis_config(axis)
    hw_v = logical_to_hardware_voltage(axis, cfg, logical_voltage)
    t_ms = min(0xFFFF, round(timeout * 1000)) if wait_until_settled else 0
    payload = struct.pack(">HiHH", _GALVO_INDEX[axis], volts_to_dac_count(hw_v), 1 if wait_until_settled else 0, t_ms)
    resp = await self._celigo.send_command(_CMD_MOVE_GALVO, payload, reply_timeout=max(self._celigo.reply_timeout, timeout + 1.0))
    if wait_until_settled:
      validate_payload_length(resp, 2, "galvo move")
      if cfg.big_move_delay > 0:
        await asyncio.sleep(cfg.big_move_delay)
    return hw_v

  async def move_both(self, x_v: float, y_v: float, wait_until_settled: bool = True, timeout: float = 6.0) -> Tuple[float, float]:
    delay = max(self._axis_config("x").big_move_delay, self._axis_config("y").big_move_delay)
    hx = await self.move_single("x", x_v, wait_until_settled=False, timeout=timeout)
    hy = await self.move_single("y", y_v, wait_until_settled=False, timeout=timeout)
    if wait_until_settled:
      deadline = time.monotonic() + timeout
      while True:
        st = await self.request_controller_status()
        if not st.x_busy and not st.y_busy:
          break
        if time.monotonic() >= deadline:
          raise TimeoutError("Galvos did not settle")
        await asyncio.sleep(0.005)
      if delay > 0:
        await asyncio.sleep(delay)
    return hx, hy

  async def home(self, magnification: Optional[int] = None, logical_filter: Optional[int] = None) -> Tuple[float, float]:
    mag = magnification or self._celigo.config.magnification
    return await self.move_both(
      self._center_voltage("x", mag, logical_filter),
      self._center_voltage("y", mag, logical_filter),
    )

  async def request_controller_status(self) -> GalvoControllerStatus:
    resp = await self._celigo.send_command(_CMD_REQUEST_CONTROLLER_STATUS)
    validate_payload_length(resp, 23, "galvo status")
    xr, yr, xd, yd = struct.unpack_from(">BBHH", resp, 0)
    fts, pl, fti = struct.unpack_from(">iii", resp, 6)
    fs = resp[18]
    ca, cts = struct.unpack_from(">hh", resp, 19)
    return GalvoControllerStatus(
      x_busy=(xr == 0),
      y_busy=(yr == 0),
      x_hardware_voltage=dac_count_to_volts(xd),
      y_hardware_voltage=dac_count_to_volts(yd),
      fire_table_size=fts,
      points_loaded=pl,
      fire_table_index=fti,
      firing_status=fs,
      capture_armed=(ca != 0),
      capture_table_size=cts,
    )

  async def calibrate(self, axis: GalvoAxisName, timeout: float = 0.9) -> bool:
    resp = await self._celigo.send_command(
      _CMD_CALIBRATE_GALVO,
      struct.pack(">HHH", _GALVO_INDEX[axis], round(timeout * 1000), 1),
    )
    validate_payload_length(resp, 2, "galvo cal")
    return struct.unpack_from(">H", resp, 0)[0] == 0

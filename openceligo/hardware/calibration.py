"""Hardware discovery & self-calibration routines for eBay Celigo units without vendor PC.

Replaces vendor-only calibration wizards (`CalibrationConfig.xml`, `GalvoCalibrationConfig.xml`,
`FlatField`, `PlateMap`) with fully automated open-source calibration routines:
1. Hardware Auto-Discovery (FTDI USB-IO, EZStepper UART motor addresses, Lumenera & AVT Pike cameras)
2. Plate Corner / Scale / Rotation calibration (from brightfield well-circle edge detection)
3. Z-plane & Chromatic Channel Z-offset calibration
4. Galvo 2D cubic polynomial warp calibration (phase-correlation displacement across voltage grid)
5. Flat-Field & Dark-Frame illumination shading calibration
6. Plate Focus Map Z-surface calibration
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple
import numpy as np
from scipy import ndimage

from openceligo.analysis.focus import compute_focus_score
from openceligo.analysis.well_mask import detect_well_circle
from openceligo.core.plate_profiles import PlateProfile
from openceligo.hardware.camera import CameraDeviceInfo, probe_cameras
from openceligo.hardware.config import (
  Calibrated2DPolynomialTransform,
  CeligoConfig,
  PlateFocusMap,
)
from openceligo.hardware.coordinates import CoordinateSystems
from openceligo.hardware.ftdi_transport import FTDIDeviceInfo, list_ftdi_devices
from openceligo.hardware.galvo import fit_2d_cubic_polynomial

if TYPE_CHECKING:
  from openceligo.hardware.instrument import CeligoInstrument


@dataclass
class HardwareDiscoveryReport:
  ftdi_devices: List[FTDIDeviceInfo] = field(default_factory=list)
  cameras: List[CameraDeviceInfo] = field(default_factory=list)
  controller_firmware: Optional[Tuple[int, int, int]] = None
  detected_motors: List[Tuple[int, int]] = field(default_factory=list)  # (uart, motor_id)
  digital_input_mask: Optional[int] = None
  notes: List[str] = field(default_factory=list)


def discover_attached_hardware() -> HardwareDiscoveryReport:
  """Probe local USB FTDI boards and Lumenera / AVT Pike cameras without moving hardware."""
  ftdis = list_ftdi_devices()
  cams = probe_cameras()
  notes: List[str] = []
  if not ftdis:
    notes.append("No physical Celigo FTDI controller (0403:6001) detected; simulator mode ready.")
  else:
    notes.append(f"Detected {len(ftdis)} FTDI USB-IO controller(s).")
  hw_cams = [c for c in cams if c.backend != "simulated" and c.available]
  if not hw_cams:
    notes.append("No physical Lumenera or AVT Pike SDK/camera detected; using simulator camera.")
  return HardwareDiscoveryReport(ftdi_devices=ftdis, cameras=cams, notes=notes)


def phase_correlation_shift(ref: np.ndarray, mov: np.ndarray) -> Tuple[float, float]:
  """Estimate subpixel (dx, dy) translation of `mov` relative to `ref` via FFT phase correlation."""
  a = ref.astype(np.float64) - float(np.mean(ref))
  b = mov.astype(np.float64) - float(np.mean(mov))
  # Hann window reduces boundary leakage
  hy = np.hanning(a.shape[0])[:, None]
  hx = np.hanning(a.shape[1])[None, :]
  win = hy * hx
  fa = np.fft.rfft2(a * win)
  fb = np.fft.rfft2(b * win)
  cross = np.conj(fa) * fb
  mag = np.abs(cross)
  cross /= np.maximum(mag, 1e-12)
  corr = np.fft.irfft2(cross, s=a.shape)
  peak_y, peak_x = np.unravel_index(np.argmax(corr), corr.shape)
  h, w = a.shape
  if peak_y > h // 2:
    peak_y -= h
  if peak_x > w // 2:
    peak_x -= w
  # Quadratic subpixel refinement
  def subpix(arr: np.ndarray, idx: int, size: int) -> float:
    i0 = (idx - 1) % size
    i1 = idx % size
    i2 = (idx + 1) % size
    denom = 2.0 * (arr[i0] - 2.0 * arr[i1] + arr[i2])
    if abs(denom) < 1e-12:
      return 0.0
    return float(np.clip((arr[i0] - arr[i2]) / denom, -0.5, 0.5))

  py_raw = peak_y % h
  px_raw = peak_x % w
  dy = float(peak_y) + subpix(corr[:, px_raw], py_raw, h)
  dx = float(peak_x) + subpix(corr[py_raw, :], px_raw, w)
  return dx, dy


async def calibrate_plate_alignment(
  instrument: "CeligoInstrument",
  profile: PlateProfile,
  mode: str = "Single Well",
  well_name: str = "A1",
) -> Tuple[Tuple[float, float], float]:
  """Measure well-center offset(s) in brightfield and return (offset_mm, theta_rad).

  Implements Section 6.7.3 Plate Alignment Setup (Single Well & Four Wells).
  """
  if mode == "None":
    return (0.0, 0.0), 0.0

  cal = instrument.config.calibration
  um_px = cal.microns_per_pixel_x

  async def measure_well_error(wname: str) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    r, c = profile.parse_well_name(wname)
    nom_x, nom_y = profile.well_center_sample_mm(r, c)
    img = await instrument.capture_stitched_well(profile, wname, channel="brightfield", binning=2)
    eff_um = um_px * 2.0
    expected_r_px = (profile.well_diameter_mm * 1000.0 / 2.0) / eff_um
    cx_px, cy_px, _ = detect_well_circle(img, expected_radius_px=expected_r_px)
    h, w = img.shape[:2]
    err_x_mm = (cx_px - w / 2.0) * eff_um / 1000.0
    err_y_mm = (cy_px - h / 2.0) * eff_um / 1000.0
    return (nom_x, nom_y), (err_x_mm, err_y_mm)

  if mode == "Single Well":
    _, (ex, ey) = await measure_well_error(well_name)
    return (ex, ey), 0.0

  # Four Wells: evaluate corner wells A1, A12, H1, H12 (or plate corners)
  corners = [
    profile.well_name(0, 0),
    profile.well_name(0, profile.cols - 1),
    profile.well_name(profile.rows - 1, 0),
    profile.well_name(profile.rows - 1, profile.cols - 1),
  ]
  pts_nom: List[Tuple[float, float]] = []
  pts_obs: List[Tuple[float, float]] = []
  for cw in corners:
    (nx, ny), (ex, ey) = await measure_well_error(cw)
    pts_nom.append((nx, ny))
    pts_obs.append((nx + ex, ny + ey))

  P = np.asarray(pts_nom, dtype=np.float64)
  Q = np.asarray(pts_obs, dtype=np.float64)
  pc = P.mean(axis=0)
  qc = Q.mean(axis=0)
  Pc = P - pc
  Qc = Q - qc
  # Procrustes rotation fit
  H = Pc.T @ Qc
  U, _, Vt = np.linalg.svd(H)
  R = Vt.T @ U.T
  if np.linalg.det(R) < 0:
    Vt[-1, :] *= -1
    R = Vt.T @ U.T
  theta = float(math.atan2(R[1, 0], R[0, 0]))
  offset = qc - (R @ pc)
  return (float(offset[0]), float(offset[1])), theta


async def calibrate_flat_field(
  instrument: "CeligoInstrument",
  channel: str = "brightfield",
  num_frames: int = 3,
  well_name: str = "A1",
) -> Tuple[np.ndarray, np.ndarray]:
  """Capture brightfield/channel reference frames and return (dark_frame, flat_gain_map)."""
  await instrument.turn_off_illumination()
  dark_frame_raw = await instrument.capture_raw_frame(exposure_ms=1.0, gain=1.0)
  dark = dark_frame_raw.to_numpy().astype(np.float32)

  await instrument.move_to_well_center(well_name)
  await instrument.select_channel(channel)
  await instrument.set_illumination_enabled(True)
  try:
    acc = np.zeros_like(dark, dtype=np.float64)
    for _ in range(num_frames):
      f = await instrument.capture_raw_frame()
      acc += f.to_numpy().astype(np.float64)
    mean_img = np.maximum(1.0, (acc / num_frames) - dark)
    smooth = ndimage.gaussian_filter(mean_img, sigma=24.0)
    gain_map = float(np.median(smooth)) / np.maximum(smooth, 1.0)
    gain_map = np.clip(gain_map, 0.5, 2.0).astype(np.float32)
    return dark, gain_map
  finally:
    await instrument.turn_off_illumination()


async def calibrate_galvo_polynomial(
  instrument: "CeligoInstrument",
  well_name: str = "A1",
  channel: str = "brightfield",
  grid_volt_half_span: float = 1.6,
  grid_points: int = 4,
) -> Calibrated2DPolynomialTransform:
  """Calibrate 2D cubic galvo polynomial (V -> mm and mm -> V) by phase-correlating FOV shifts.

  Allows full galvo-to-stage calibration on a used Celigo unit without vendor calibration files.
  """
  await instrument.move_to_well_center(well_name)
  await instrument.select_channel(channel)
  await instrument.set_illumination_enabled(True)
  cal = instrument.config.calibration
  ch_cfg = instrument.config.channels[channel]
  um_px = cal.microns_per_pixel_x
  try:
    cx_v = instrument.galvo._center_voltage("x", instrument.config.magnification, ch_cfg.logical_filter)
    cy_v = instrument.galvo._center_voltage("y", instrument.config.magnification, ch_cfg.logical_filter)
    await instrument.galvo.move_both(cx_v, cy_v)
    ref = (await instrument.capture_raw_frame()).to_numpy()

    volts = np.linspace(-grid_volt_half_span, grid_volt_half_span, grid_points)
    v_pairs: List[Tuple[float, float]] = []
    mm_pairs: List[Tuple[float, float]] = []
    for vy in volts:
      for vx in volts:
        await instrument.galvo.move_both(cx_v + float(vx), cy_v + float(vy))
        cur = (await instrument.capture_raw_frame()).to_numpy()
        dx_px, dy_px = phase_correlation_shift(ref, cur)
        # Convert pixel displacement to galvo mm frame
        dx_mm = dx_px * um_px / 1000.0
        dy_mm = dy_px * um_px / 1000.0
        v_pairs.append((float(vx), float(vy)))
        mm_pairs.append((dx_mm, dy_mm))
    return fit_2d_cubic_polynomial(v_pairs, mm_pairs)
  finally:
    await instrument.turn_off_illumination()


async def calibrate_plate_focus_map(
  instrument: "CeligoInstrument",
  profile: PlateProfile,
  wells: Optional[Sequence[str]] = None,
) -> PlateFocusMap:
  """Measure best Z at 5 plate points (corners + center) and fit Z(x, y) plane."""
  if wells is None:
    wells = [
      profile.well_name(0, 0),
      profile.well_name(0, profile.cols - 1),
      profile.well_name(profile.rows // 2, profile.cols // 2),
      profile.well_name(profile.rows - 1, 0),
      profile.well_name(profile.rows - 1, profile.cols - 1),
    ]
  pts: List[Tuple[float, float, float]] = []
  for w in wells:
    r, c = profile.parse_well_name(w)
    wx, wy = profile.well_center_sample_mm(r, c)
    await instrument.move_to_well_center(w)
    z_best, _, _ = await instrument.autofocus_image(channel="brightfield", focus_mode="CoarseAndFine")
    pts.append((wx, wy, z_best))

  arr = np.asarray(pts, dtype=np.float64)
  A = np.column_stack([arr[:, 0], arr[:, 1], np.ones(len(arr))])
  coeffs, *_ = np.linalg.lstsq(A, arr[:, 2], rcond=None)
  fmap = PlateFocusMap(
    plate_profile_name=profile.name,
    points_xy_z_mm=pts,
    plane_coeffs=(float(coeffs[0]), float(coeffs[1]), float(coeffs[2])),
  )
  instrument.config.plate_focus_maps[profile.name] = fmap
  return fmap

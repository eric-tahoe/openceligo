"""Realistic Celigo hardware & organoid optical simulator.

Implements:
- `VirtualFTDIController`: full Fletcher-16 binary packet & OEM EZStepper motor emulation
- `SimulatedCameraBackend`: focus-aware brightfield (Bright/Dark Focus halos, Fig. 58) &
  4-channel fluorescence organoid/spheroid + plate meniscus renderer
"""

from __future__ import annotations

import asyncio
import math
import struct
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple
import numpy as np
from scipy import ndimage

from openceligo.core.plate_profiles import PLATE_PROFILE_BY_NAME, PlateProfile
from openceligo.hardware.camera import CameraFrame
from openceligo.hardware.config import CeligoConfig
from openceligo.hardware.coordinates import CoordinateSystems
from openceligo.hardware.galvo import dac_count_to_volts, evaluate_polynomial, volts_to_dac_count
from openceligo.hardware.protocol import (
  ACK_OK,
  TX_HEADER_SIZE,
  build_response_packet,
  fletcher16,
)


@dataclass
class VirtualOrganoid:
  cx_mm: float
  cy_mm: float
  radius_um: float
  aspect: float
  angle_rad: float
  buds: int
  bud_amp: float
  viable_fraction: float  # 0..1 (controls green Calcein vs red PI necrotic core)
  hoechst_intensity: float
  far_red_intensity: float
  opacity: float


@dataclass
class VirtualWellContent:
  well_name: str
  center_x_mm: float
  center_y_mm: float
  well_radius_mm: float
  z_bottom_mm: float
  organoids: List[VirtualOrganoid]
  cells_xy_mm: np.ndarray  # Nx2 adherent/background cells


class VirtualCeligoWorld:
  """Shared physical state between VirtualFTDIController and SimulatedCameraBackend."""

  def __init__(self, config: CeligoConfig, seed: int = 2026) -> None:
    self.config = config
    self.seed = seed
    self.rng = np.random.default_rng(seed)

    # Motors: 1=X, 2=Y, 3=Z, 4=Dichroic
    self.motor_ticks: Dict[int, int] = {1: 1500, 2: 5000, 3: 6500, 4: 0}
    self.motor_modes: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
    self.motor_ratios: Dict[int, float] = {1: 256.0, 2: 256.0, 3: 32.0, 4: 25.6}
    self.motor_scurve: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
    self.motor_acc: Dict[int, int] = {1: 1000, 2: 1000, 3: 1000, 4: 1000}
    self.motor_vel: Dict[int, int] = {1: 3000, 2: 3000, 3: 3000, 4: 5000}

    # Galvos
    self.galvo_dac: Dict[int, int] = {
      0: volts_to_dac_count(-5.0),
      1: volts_to_dac_count(5.0),
    }

    # Digital & Analog IOs
    self.digital_out_mask: int = 0
    self.digital_in_mask: int = 0
    self.analog_out: Dict[int, int] = {0: 0, 1: 0, 2: 0, 3: 0}

    # Plate & slight mechanical misalignment for Plate Alignment testing
    self.plate_profile: PlateProfile = PLATE_PROFILE_BY_NAME["96-Well Nexcelom3D ULA-96U Plate"]
    self.plate_misalign_x_mm: float = 0.14
    self.plate_misalign_y_mm: float = -0.11
    self.plate_misalign_theta_rad: float = 0.0025
    self.plate_tilt_x_mm_per_mm: float = 0.0004
    self.plate_tilt_y_mm_per_mm: float = -0.0003
    self.time_day: float = 0.0
    self._well_cache: Dict[Tuple[str, float], VirtualWellContent] = {}

  def set_plate_profile(self, profile: PlateProfile, time_day: float = 0.0) -> None:
    if profile.name != self.plate_profile.name or abs(time_day - self.time_day) > 1e-9:
      self.plate_profile = profile
      self.time_day = time_day
      self._well_cache.clear()

  def _axis_mm(self, axis_name: str, ticks: int) -> float:
    ax = getattr(self.config.hardware, f"{axis_name}_axis")
    direction = -1.0 if ax.invert_axis_direction else 1.0
    return (ticks * ax.mm_per_encoder_tick - ax.home_offset) * direction

  @property
  def stage_x_mm(self) -> float:
    return self._axis_mm("x", self.motor_ticks[1])

  @property
  def stage_y_mm(self) -> float:
    return self._axis_mm("y", self.motor_ticks[2])

  @property
  def z_mm(self) -> float:
    return self._axis_mm("z", self.motor_ticks[3])

  @property
  def dichroic_physical_pos(self) -> int:
    fw = self.config.hardware.dichroic_filter_wheel
    tpp = fw.encoder_ticks_per_revolution // fw.number_of_filters
    offset = round(fw.home_offset)
    rel = (self.motor_ticks[4] - offset) % fw.encoder_ticks_per_revolution
    return int(round(rel / tpp)) % fw.number_of_filters + 1

  def active_illumination_channel(self) -> str:
    """Infer active illumination from analog outputs + FL digital bits."""
    bf_dac = self.analog_out.get(0, 0)
    fl_dac = self.analog_out.get(2, 0)
    strobe_bit = 1 << 2
    if fl_dac > 100 and (self.digital_out_mask & strobe_bit):
      bit0 = 1 if (self.digital_out_mask & (1 << 0)) else 0
      bit1 = 1 if (self.digital_out_mask & (1 << 1)) else 0
      bit_val = (bit0 << 1) | bit1
      return {0: "blue", 1: "green", 2: "red", 3: "far_red"}.get(bit_val, "green")
    if bf_dac > 50:
      return "brightfield"
    return "dark"

  def galvo_sample_offset_mm(self) -> Tuple[float, float]:
    gx_cfg = self.config.hardware.x_galvo
    gy_cfg = self.config.hardware.y_galvo
    vx_hw = dac_count_to_volts(self.galvo_dac[0])
    vy_hw = dac_count_to_volts(self.galvo_dac[1])
    vx_log = -vx_hw if gx_cfg.invert_voltage else vx_hw
    vy_log = -vy_hw if gy_cfg.invert_voltage else vy_hw
    ch = self.active_illumination_channel()
    lf = self.config.channels.get(ch, self.config.channels["brightfield"]).logical_filter
    mag = self.config.magnification
    cx = self.config.galvo_optical_calibration.x.magnifications[mag].center_voltage
    cy = self.config.galvo_optical_calibration.y.magnifications[mag].center_voltage
    cx += self.config.galvo_optical_calibration.x.logical_filter_offsets.get(lf, 0.0)
    cy += self.config.galvo_optical_calibration.y.logical_filter_offsets.get(lf, 0.0)
    dvx, dvy = vx_log - cx, vy_log - cy
    poly = self.config.galvo_calibrations.get(lf)
    if poly:
      gx_mm, gy_mm = evaluate_polynomial(poly.forward, dvx, dvy)
    else:
      gx_mm, gy_mm = dvx * 1.3, dvy * 1.3
    return (-gx_mm, gy_mm)

  def _well_content(self, row: int, col: int) -> VirtualWellContent:
    wname = self.plate_profile.well_name(row, col)
    key = (wname, self.time_day)
    if key in self._well_cache:
      return self._well_cache[key]

    cx, cy = self.plate_profile.well_center_sample_mm(row, col)
    r_mm = self.plate_profile.well_diameter_mm / 2.0
    rng = np.random.default_rng(abs(hash((self.seed, self.plate_profile.name, wname))) % (2**32))

    # Dose-response across columns: col 0 = vehicle control (large healthy organoids),
    # higher cols = increasing drug concentration (smaller, less viable, PI-positive cores)
    col_frac = col / max(1, self.plate_profile.cols - 1)
    growth_factor = 1.0 + 0.14 * self.time_day * (1.0 - 0.72 * col_frac)
    viability = max(0.12, min(0.96, 0.94 - 0.78 * (col_frac ** 1.35) - 0.015 * self.time_day * col_frac))

    organoids: List[VirtualOrganoid] = []
    if self.plate_profile.bottom_type == "u_bottom":
      # Single centered 3D organoid/spheroid in ULA U-bottom plate
      base_r = rng.uniform(135.0, 175.0) * growth_factor
      organoids.append(
        VirtualOrganoid(
          cx_mm=cx + rng.normal(0.0, 0.08),
          cy_mm=cy + rng.normal(0.0, 0.08),
          radius_um=base_r,
          aspect=rng.uniform(0.84, 0.97),
          angle_rad=rng.uniform(0, math.pi),
          buds=int(rng.integers(0, 5)) if viability > 0.55 else int(rng.integers(3, 8)),
          bud_amp=0.07 if viability > 0.55 else 0.16,
          viable_fraction=viability,
          hoechst_intensity=rng.uniform(140.0, 185.0),
          far_red_intensity=rng.uniform(100.0, 150.0),
          opacity=0.82,
        )
      )
    else:
      # Multiple Matrigel / suspension organoids across the flat well
      n_org = int(rng.integers(5, 11)) if self.plate_profile.wells >= 96 else int(rng.integers(12, 24))
      for _ in range(n_org):
        rad_dist = math.sqrt(rng.uniform(0.02, 0.65)) * r_mm
        ang = rng.uniform(0, 2 * math.pi)
        base_r = rng.uniform(55.0, 125.0) * growth_factor
        organoids.append(
          VirtualOrganoid(
            cx_mm=cx + rad_dist * math.cos(ang),
            cy_mm=cy + rad_dist * math.sin(ang),
            radius_um=base_r,
            aspect=rng.uniform(0.68, 0.96),
            angle_rad=rng.uniform(0, math.pi),
            buds=int(rng.integers(2, 7)),
            bud_amp=rng.uniform(0.06, 0.18),
            viable_fraction=max(0.08, min(0.98, viability + rng.normal(0, 0.06))),
            hoechst_intensity=rng.uniform(130.0, 180.0),
            far_red_intensity=rng.uniform(95.0, 155.0),
            opacity=0.72,
          )
        )

    # Background single adherent cells / debris
    n_cells = 35 if self.plate_profile.wells >= 96 else 70
    r_pts = np.sqrt(rng.uniform(0.0, 0.85, n_cells)) * r_mm
    t_pts = rng.uniform(0.0, 2.0 * math.pi, n_cells)
    cells_xy = np.column_stack([cx + r_pts * np.cos(t_pts), cy + r_pts * np.sin(t_pts)])

    z_local = self.config.calibration.calibrated_z_position + self.plate_tilt_x_mm_per_mm * (cx - 60.0) + self.plate_tilt_y_mm_per_mm * (cy - 40.0)
    wc = VirtualWellContent(wname, cx, cy, r_mm, z_local, organoids, cells_xy)
    self._well_cache[key] = wc
    return wc

  def hwaf_signal_voltage(self) -> float:
    """Simulate hardware auto-focus optical displacement reflection peak at plate bottom."""
    coords = CoordinateSystems.from_config(self.config.calibration, self.config.hardware_defaults)
    sx, sy = coords.stage_mm_to_sample_mm(self.stage_x_mm, self.stage_y_mm)
    gx, gy = self.galvo_sample_offset_mm()
    px, py = sx + gx, sy + gy
    z_bottom = (
      self.config.calibration.calibrated_z_position
      + self.plate_tilt_x_mm_per_mm * (px - 60.0)
      + self.plate_tilt_y_mm_per_mm * (py - 40.0)
      - 0.045
    )
    dz = self.z_mm - z_bottom
    hwaf_power = self.analog_out.get(1, 0) / 4095.0
    return (0.2 + 8.5 * math.exp(-(dz * dz) / (2 * 0.018 * 0.018))) * max(0.2, hwaf_power)

  def render_frame(
    self,
    width: int,
    height: int,
    bit_depth: int,
    exposure_ms: float,
    gain: float,
    binning: int = 1,
  ) -> np.ndarray:
    """Render physically realistic brightfield or fluorescence FOV at current stage/galvo/Z."""
    cal = self.config.calibration
    coords = CoordinateSystems.from_config(cal, self.config.hardware_defaults)
    sx_nom, sy_nom = coords.stage_mm_to_sample_mm(self.stage_x_mm, self.stage_y_mm)
    gx, gy = self.galvo_sample_offset_mm()
    fov_cx_nom, fov_cy_nom = sx_nom + gx, sy_nom + gy

    # Apply physical plate misalignment in sample space
    dx_m = fov_cx_nom - self.plate_misalign_x_mm
    dy_m = fov_cy_nom - self.plate_misalign_y_mm
    c_t = math.cos(-self.plate_misalign_theta_rad)
    s_t = math.sin(-self.plate_misalign_theta_rad)
    fov_cx = dx_m * c_t - dy_m * s_t
    fov_cy = dx_m * s_t + dy_m * c_t

    um_x = cal.microns_per_pixel_x * binning
    um_y = cal.microns_per_pixel_y * binning
    fov_w_mm = width * um_x / 1000.0
    fov_h_mm = height * um_y / 1000.0

    # Downsample grid for blazing-fast rendering when 2048x2048, or render directly at target size
    render_scale = 2 if width >= 1536 else 1
    rw, rh = width // render_scale, height // render_scale
    step_x_mm = fov_w_mm / rw
    step_y_mm = fov_h_mm / rh

    xs = fov_cx + (np.arange(rw) - (rw - 1) / 2.0) * step_x_mm
    ys = fov_cy + (np.arange(rh) - (rh - 1) / 2.0) * step_y_mm
    XX, YY = np.meshgrid(xs, ys)

    ch = self.active_illumination_channel()
    is_bf = ch == "brightfield"

    # Find only wells whose circle actually intersects this FOV!
    col_est = int(round((fov_cx - self.plate_profile.a1_x_mm) / max(0.1, self.plate_profile.pitch_x_mm)))
    row_est = int(round((fov_cy - self.plate_profile.a1_y_mm) / max(0.1, self.plate_profile.pitch_y_mm)))
    fov_half_diag = math.hypot(fov_w_mm, fov_h_mm) / 2.0
    nearby_wells: List[VirtualWellContent] = []
    for r in range(max(0, row_est - 1), min(self.plate_profile.rows, row_est + 2)):
      for c in range(max(0, col_est - 1), min(self.plate_profile.cols, col_est + 2)):
        w_cand = self._well_content(r, c)
        if math.hypot(w_cand.center_x_mm - fov_cx, w_cand.center_y_mm - fov_cy) <= (w_cand.well_radius_mm + fov_half_diag + 0.3):
          nearby_wells.append(w_cand)

    # Vignetting / flat-field shading profile
    nx = (np.arange(rw) - (rw - 1) / 2.0) / max(1.0, rw / 2.0)
    ny = (np.arange(rh) - (rh - 1) / 2.0) / max(1.0, rh / 2.0)
    vignette = 1.0 - 0.10 * (ny[:, None] ** 2 + nx[None, :] ** 2)

    ch_cfg = self.config.channels.get(ch, self.config.channels["brightfield"])
    exp_scale = max(0.05, min(6.0, (exposure_ms / 1.0 if is_bf else exposure_ms / 45.0) * max(0.5, gain)))
    light_frac = (self.analog_out.get(0 if is_bf else 2, 2000) / 4095.0) if ch != "dark" else 0.0

    if ch == "dark":
      img_f = np.full((rh, rw), 4.0, dtype=np.float32)
    elif is_bf:
      # Uniform brightfield background ~155 at 1ms, 80% intensity
      img_f = np.full((rh, rw), 165.0 * vignette * max(0.2, light_frac * 1.25) * min(1.8, exp_scale), dtype=np.float32)
    else:
      img_f = np.full((rh, rw), 11.0 + 4.0 * vignette, dtype=np.float32)

    # Track minimum distance to any well so inter-well masking applies once across the whole plate
    min_dist_well = np.full((rh, rw), 1e6, dtype=np.float32)
    well_rad_ref = self.plate_profile.well_diameter_mm / 2.0
    dz_center = 0.0
    best_well_d = 1e9

    for w in nearby_wells:
      dist_well = np.hypot(XX - w.center_x_mm, YY - w.center_y_mm)
      min_dist_well = np.minimum(min_dist_well, dist_well)
      well_rad_ref = w.well_radius_mm
      d_c = float(math.hypot(fov_cx - w.center_x_mm, fov_cy - w.center_y_mm))
      if d_c < best_well_d:
        best_well_d = d_c
        dz_center = self.z_mm - (w.z_bottom_mm + ch_cfg.z_offset_to_brightfield_mm)

      # Well meniscus shading in brightfield
      if is_bf:
        meniscus = np.exp(-((dist_well - (w.well_radius_mm - 0.06)) ** 2) / (2 * 0.07 ** 2))
        img_f -= 72.0 * meniscus
        if self.plate_profile.bottom_type == "u_bottom":
          in_w = dist_well <= w.well_radius_mm
          img_f[in_w] *= (1.0 - 0.14 * np.clip(dist_well[in_w] / w.well_radius_mm, 0, 1) ** 2)

      dz = self.z_mm - (w.z_bottom_mm + ch_cfg.z_offset_to_brightfield_mm)

      # Render 3D Organoids / Spheroids
      for org in w.organoids:
        dx = (XX - org.cx_mm) * 1000.0
        dy = (YY - org.cy_mm) * 1000.0
        if np.min(dx * dx + dy * dy) > ((org.radius_um * 1.9) ** 2):
          continue
        ca, sa = math.cos(org.angle_rad), math.sin(org.angle_rad)
        rx = dx * ca + dy * sa
        ry = (-dx * sa + dy * ca) / max(0.3, org.aspect)
        theta = np.arctan2(ry, rx)
        r_eff = org.radius_um * (1.0 + org.bud_amp * np.cos(org.buds * theta + 0.5) + 0.04 * np.sin(3 * theta))
        r_norm = np.hypot(rx, ry) / np.maximum(1.0, r_eff)
        inside = r_norm <= 1.0

        if is_bf:
          # Optical thickness absorption + Celigo Bright Focus / Dark Focus diffraction halo!
          core_absorb = np.exp(-1.7 * (r_norm ** 2)) * inside
          edge_ring = np.exp(-((r_norm - 0.94) ** 2) / (2 * 0.075 ** 2))
          phase_sign = np.clip(-dz / 0.028, -1.0, 1.0)
          img_f -= (95.0 * org.opacity * core_absorb + 48.0 * edge_ring) * (1.0 - 0.35 * max(0.0, phase_sign))
          if phase_sign > 0:
            bright_center = np.exp(-(r_norm ** 2) / (2 * 0.42 ** 2)) * inside
            img_f += 55.0 * phase_sign * bright_center
        else:
          if ch == "blue":
            sig = org.hoechst_intensity * (0.65 + 0.35 * np.cos(r_norm * 2.2) ** 2) * inside
          elif ch == "green":
            rim = np.exp(-((r_norm - 0.72) ** 2) / (2 * 0.25 ** 2))
            core = (1.0 - 0.7 * (1.0 - org.viable_fraction)) * np.exp(-1.5 * r_norm ** 2)
            sig = 195.0 * org.viable_fraction * np.clip(rim + core, 0, 1.2) * inside
          elif ch == "red":
            dead = 1.0 - org.viable_fraction
            necrotic_core = np.exp(-(r_norm ** 2) / (2 * 0.45 ** 2))
            sig = 215.0 * (0.12 + 1.15 * dead) * necrotic_core * inside
          else:
            sig = org.far_red_intensity * np.exp(-0.9 * r_norm ** 2) * inside
          img_f += sig * exp_scale * max(0.2, light_frac * 1.25)

      # Render smaller single adherent cells using local slice patches (50x faster!)
      cell_r_mm = 0.011
      patch_half_px_x = max(4, int(math.ceil(0.025 / step_x_mm)))
      patch_half_px_y = max(4, int(math.ceil(0.025 / step_y_mm)))
      phase_sign = float(np.clip(-dz / 0.028, -1.0, 1.0))
      for cx_c, cy_c in w.cells_xy_mm:
        if abs(cx_c - fov_cx) > fov_w_mm * 0.55 or abs(cy_c - fov_cy) > fov_h_mm * 0.55:
          continue
        ix = int(round((cx_c - xs[0]) / step_x_mm))
        iy = int(round((cy_c - ys[0]) / step_y_mm))
        x0, x1 = max(0, ix - patch_half_px_x), min(rw, ix + patch_half_px_x + 1)
        y0, y1 = max(0, iy - patch_half_px_y), min(rh, iy + patch_half_px_y + 1)
        if x1 <= x0 or y1 <= y0:
          continue
        d2 = (XX[y0:y1, x0:x1] - cx_c) ** 2 + (YY[y0:y1, x0:x1] - cy_c) ** 2
        if is_bf:
          ring = np.exp(-((np.sqrt(d2) - cell_r_mm) ** 2) / (2 * (0.0035) ** 2))
          core = np.exp(-d2 / (2 * (0.0045) ** 2))
          img_f[y0:y1, x0:x1] -= 42.0 * ring
          img_f[y0:y1, x0:x1] += (38.0 * phase_sign - 28.0 * (1.0 - max(0.0, phase_sign))) * core
        elif ch in ("blue", "green"):
          img_f[y0:y1, x0:x1] += 130.0 * np.exp(-d2 / (2 * (0.0055) ** 2)) * exp_scale

    # Attenuate pixels outside all wells once
    if is_bf:
      img_f[min_dist_well > well_rad_ref] *= 0.42
    else:
      img_f[min_dist_well > well_rad_ref] *= 0.3

    # Apply focus blur across the whole FOV proportional to defocus distance
    sigma_defocus = abs(dz_center) * 55.0 / render_scale
    if sigma_defocus > 0.45:
      img_f = ndimage.gaussian_filter(img_f, sigma=min(9.0, sigma_defocus))

    if render_scale > 1:
      img_f = np.repeat(np.repeat(img_f, render_scale, axis=0), render_scale, axis=1)[:height, :width]

    # Add realistic detector noise
    noise = self.rng.normal(0.0, 2.2 * max(0.8, gain), size=(height, width)).astype(np.float32)
    img_f = img_f + noise

    if bit_depth > 8:
      return np.clip(img_f * 256.0, 0, 65535).astype(np.uint16)
    return np.clip(img_f, 0, 255).astype(np.uint8)


class VirtualFTDIController:
  """In-memory FTDI transport emulating the exact Celigo USB-IO board & EZStepper protocol."""

  def __init__(self, world: VirtualCeligoWorld) -> None:
    self.world = world
    self._rx_buf: bytearray = bytearray()
    self._tx_queue: Deque[bytes] = deque()
    self._open = False

  async def setup(self) -> None:
    self._open = True

  async def stop(self) -> None:
    self._open = False

  async def set_baudrate(self, baudrate: int) -> None:
    return None

  async def set_line_property(self, bits: int, stop_bits: int, parity: int) -> None:
    return None

  async def set_latency_timer(self, latency_ms: int) -> None:
    return None

  async def usb_purge_rx_buffer(self) -> None:
    self._rx_buf.clear()

  async def usb_purge_tx_buffer(self) -> None:
    self._tx_queue.clear()

  async def write(self, data: bytes) -> int:
    self._rx_buf.extend(data)
    while len(self._rx_buf) >= TX_HEADER_SIZE:
      total_len = struct.unpack_from(">i", self._rx_buf, 5)[0]
      if len(self._rx_buf) < total_len:
        break
      pkt = bytes(self._rx_buf[:total_len])
      del self._rx_buf[:total_len]
      resp = self._handle_packet(pkt)
      self._tx_queue.append(resp)
    return len(data)

  async def read(self, size: int) -> bytes:
    if not self._tx_queue:
      return b""
    out = bytearray()
    while self._tx_queue and len(out) < size:
      head = self._tx_queue[0]
      take = min(len(head), size - len(out))
      out.extend(head[:take])
      if take == len(head):
        self._tx_queue.popleft()
      else:
        self._tx_queue[0] = head[take:]
    return bytes(out)

  def _handle_packet(self, pkt: bytes) -> bytes:
    opcode = pkt[0]
    seq = struct.unpack_from(">i", pkt, 1)[0]
    if (pkt[9], pkt[10]) != fletcher16(pkt, 9):
      return build_response_packet(1, opcode, seq, b"")
    payload = pkt[TX_HEADER_SIZE:]

    if opcode in (3, 25, 29):  # ABORT, RESET, SET_GALVO_WINDOW
      return build_response_packet(ACK_OK, opcode, seq, b"")
    if opcode == 23:  # CONTROLLER_STATUS
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">II", 0, 0))
    if opcode == 22:  # SEND_CONFIG -> firmware 1.5.2
      fw = (1 << 16) | (5 << 8) | 2
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">hii", 0, fw, 512))
    if opcode == 9:  # SEND_MOTOR_CONFIG (8 UARTs x 5 bytes = 40 bytes)
      buf = bytearray([127] * 40)
      for idx, mid in enumerate((1, 2, 3, 4)):
        buf[idx * 5] = 0
        buf[idx * 5 + 1] = mid
      return build_response_packet(ACK_OK, opcode, seq, bytes(buf))
    if opcode == 15:  # READ_DIG_PORT
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">H", self.world.digital_in_mask))
    if opcode == 16:  # SET_DIG_PORT_BITS
      mask = struct.unpack_from(">H", payload, 0)[0]
      self.world.digital_out_mask |= mask
      return build_response_packet(ACK_OK, opcode, seq, b"")
    if opcode == 17:  # CLEAR_DIG_PORT_BITS
      mask = struct.unpack_from(">H", payload, 0)[0]
      self.world.digital_out_mask &= ~mask
      return build_response_packet(ACK_OK, opcode, seq, b"")
    if opcode == 34:  # GET_DIG_OUT_VALUE
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">H", self.world.digital_out_mask))
    if opcode == 18:  # WRITE_DA_CHANNEL
      ch, cnt = struct.unpack_from(">HH", payload, 0)
      self.world.analog_out[ch] = cnt
      return build_response_packet(ACK_OK, opcode, seq, b"")
    if opcode == 35:  # GET_ANALOG_OUT_VALUE
      ch = struct.unpack_from(">H", payload, 0)[0]
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">HH", ch, self.world.analog_out.get(ch, 0)))
    if opcode == 20:  # READ_AD_CHANNEL
      ch = struct.unpack_from(">H", payload, 0)[0]
      if ch == 1:  # HWAF signal
        cnt = min(4095, max(0, int(self.world.hwaf_signal_voltage() / 10.0 * 4095)))
      else:
        cnt = 2048
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">H", cnt))
    if opcode == 7:  # MOVE_GALVO
      ax, dac, wait, _ = struct.unpack_from(">HiHH", payload, 0)
      self.world.galvo_dac[ax] = dac
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">H", 0) if wait else b"")
    if opcode == 12:  # REQUEST_GALVO_STATUS
      resp = struct.pack(
        ">BBHHiiiBhh",
        1,
        1,
        self.world.galvo_dac[0],
        self.world.galvo_dac[1],
        256,
        0,
        0,
        0,
        0,
        0,
      )
      return build_response_packet(ACK_OK, opcode, seq, resp)
    if opcode == 27:  # CALIBRATE_GALVO
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">H", 0))
    if opcode == 43:  # SIGNAL_DIAGNOSTICS
      sub = struct.unpack_from(">h", payload, 0)[0]
      val = 0 if sub in (1, 2, 3, 4, 5) else self.world.motor_ticks.get(1, 0)
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">i", val))
    if opcode == 46:  # READ_BARCODE_MSG
      bc = b"SIM-PLATE-001"
      return build_response_packet(ACK_OK, opcode, seq, struct.pack(">HH", 0, len(bc)) + bc)
    if opcode == 47:  # MOTOR_QUERY_WLEN (OEM STX + addr + '1' + tokens + ETX + csum)
      return build_response_packet(ACK_OK, opcode, seq, self._handle_oem_motor(payload))
    return build_response_packet(ACK_OK, opcode, seq, b"")

  def _handle_oem_motor(self, frame: bytes) -> bytes:
    start = frame.find(b"\x02")
    end = frame.find(b"\x03", start + 1)
    body = frame[start + 1 : end].decode("latin-1")
    addr_ch = body[0]
    addr = int(addr_ch) if addr_ch.isdigit() else ord(addr_ch) - 48
    tokens = body[2:]  # skip '1'
    if tokens.endswith("R"):
      tokens = tokens[:-1]

    reply_text = ""
    if tokens == "&":
      reply_text = "EZStepper v7.16"
    elif tokens == "?8":
      reply_text = str(self.world.motor_ticks.get(addr, 0))
    elif tokens == "?aE":
      reply_text = str(round(self.world.motor_ratios.get(addr, 256.0) * 1000))
    elif tokens == "?4":
      # Opto 1 active at position 1 on filter wheel (4) or negative limit on linear axes
      ticks = self.world.motor_ticks.get(addr, 0)
      if addr == 4:
        fw = self.world.config.hardware.dichroic_filter_wheel
        is_pos1 = ((ticks - round(fw.home_offset)) % fw.encoder_ticks_per_revolution) == 0
        flags = 0x04 if is_pos1 else 0x00
        if fw.limit_polarity == 1:
          flags = (~flags) & 0x1F
        reply_text = str(flags)
      else:
        reply_text = "4" if ticks <= 0 else "0"
    elif tokens == "Q":
      reply_text = ""
    else:
      self._apply_ez_tokens(addr, tokens)

    # Status byte 0x60 = 0x40 | 0x20 (ready, no error)
    payload_bytes = b"0`" + reply_text.encode("latin-1")
    resp_frame = b"\x02" + payload_bytes + b"\x03"
    csum = 0
    for b in resp_frame:
      csum ^= b
    full = resp_frame + bytes([csum])
    return struct.pack(">HH", 0, len(full)) + full

  def _apply_ez_tokens(self, addr: int, tokens: str) -> None:
    i = 0
    while i < len(tokens):
      # Two-char commands: aE, au, aC, ac, aP, aj
      if tokens[i] == "a" and i + 1 < len(tokens):
        cmd = tokens[i : i + 2]
        i += 2
      else:
        cmd = tokens[i]
        i += 1
      j = i
      if j < len(tokens) and tokens[j] in "+-":
        j += 1
      while j < len(tokens) and tokens[j].isdigit():
        j += 1
      val = int(tokens[i:j]) if j > i else 0
      i = j
      if cmd == "A":
        self.world.motor_ticks[addr] = val
      elif cmd == "P":
        self.world.motor_ticks[addr] = self.world.motor_ticks.get(addr, 0) + val
      elif cmd == "D":
        self.world.motor_ticks[addr] = max(0, self.world.motor_ticks.get(addr, 0) - val)
      elif cmd == "Z":
        self.world.motor_ticks[addr] = 0
      elif cmd == "V":
        self.world.motor_vel[addr] = val
      elif cmd == "L":
        self.world.motor_acc[addr] = val
      elif cmd == "aj":
        self.world.motor_scurve[addr] = val
      elif cmd == "aE":
        self.world.motor_ratios[addr] = val / 1000.0
      elif cmd == "n":
        self.world.motor_modes[addr] = val


class SimulatedCameraBackend:
  """Simulated camera backend rendering live VirtualCeligoWorld images."""

  def __init__(self, world: VirtualCeligoWorld) -> None:
    self.world = world
    self._open = False
    self.width = 2048
    self.height = 2048
    self.bit_depth = 8
    self.exposure_ms = 1.2
    self.gain = 1.0
    self.binning = 1

  @property
  def is_open(self) -> bool:
    return self._open

  @property
  def backend_name(self) -> str:
    return "OpenCeligo Organoid Optical Simulator"

  async def setup(self) -> None:
    self._open = True

  async def stop(self) -> None:
    self._open = False

  async def set_exposure(self, exposure_ms: float) -> float:
    self.exposure_ms = float(exposure_ms)
    return self.exposure_ms

  async def set_gain(self, gain: float) -> float:
    self.gain = float(gain)
    return self.gain

  async def set_frame_format(
    self,
    width: int,
    height: int,
    x_offset: Optional[int] = None,
    y_offset: Optional[int] = None,
    binning: int = 1,
  ) -> Tuple[int, int]:
    self.width = width
    self.height = height
    self.binning = binning
    return width, height

  async def capture(self, flush_frames: int = 2) -> CameraFrame:
    arr = await asyncio.to_thread(
      self.world.render_frame,
      self.width,
      self.height,
      self.bit_depth,
      self.exposure_ms,
      self.gain,
      self.binning,
    )
    return CameraFrame(
      data=arr.tobytes(),
      width=self.width,
      height=self.height,
      bit_depth=self.bit_depth,
      exposure_ms=self.exposure_ms,
      gain=self.gain,
      captured_at=time.time(),
      binning=self.binning,
    )

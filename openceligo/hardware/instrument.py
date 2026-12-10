"""High-level Celigo instrument coordinator surpassing PyLabRobot capabilities.

Implements every hardware workflow in the Celigo User Guide v5.2:
- Auto-discovery of FTDI USB-IO, Lumenera USB, AVT Pike IEEE-1394b, or Physics Simulator
- Smooth S-curve vs Fast stage motion + Settling Time (Section 6.7.2)
- Plate Alignment Setup: None / Single Well / Four Wells (Section 6.7.3)
- All 4 Focus Types: None, Hardware Auto Focus (HWAF), Image Based Auto Focus, Plate Map
- All 8 Focus Modes (Fine, CoarseAndFine, BF-Mode1..6) & Target Focal Planes (Bright/Dark/Best Contrast)
- Separate Focus Channel & per-channel Focus Offsets (Section 6.7.4.4, 6.9)
- 1 um/px and 2 um/px Acquisition Resolution binning (Section 6.7.1.1)
- Custom Channel Auto Calc + Auto Exposure/Gain Channel Priority & Frequency (Section 6.7.1.2)
- Sampling & Off-Axis 384/1536 scanning + FOV Stitching + Flat-field shading correction
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import struct
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple
import numpy as np

from openceligo.analysis.focus import FOCUS_MODES, compute_focus_score
from openceligo.analysis.stitching import apply_flat_field, stitch_well_fovs
from openceligo.core.models import (
  ChannelAcquisitionConfig,
  FocusSettings,
  MotionControlSettings,
  ScanAcquisitionSettings,
)
from openceligo.core.plate_profiles import PLATE_PROFILE_BY_NAME, PlateProfile
from openceligo.hardware.calibration import calibrate_plate_alignment
from openceligo.hardware.camera import (
  AVTPikeCameraBackend,
  CameraBackend,
  CameraFrame,
  LumeneraCameraBackend,
)
from openceligo.hardware.config import CeligoConfig
from openceligo.hardware.coordinates import CoordinateSystems
from openceligo.hardware.errors import CeligoError
from openceligo.hardware.ftdi_transport import LibFTDITransport, SerialTransport, list_ftdi_devices
from openceligo.hardware.galvo import Galvo
from openceligo.hardware.motors import Axis, FilterWheel, LinearAxis, MotorController, StageMotionMode
from openceligo.hardware.navigation import PlannedFOV, plan_well_fovs, well_fov_grid_shape
from openceligo.hardware.protocol import (
  ACK_OK,
  ACK_RETRYABLE,
  RX_HEADER_SIZE,
  build_command_packet,
  complete_cleanup,
  fletcher16,
  validate_payload_length,
)
from openceligo.hardware.simulator import (
  SimulatedCameraBackend,
  VirtualCeligoWorld,
  VirtualFTDIController,
)

logger = logging.getLogger(__name__)

_CMD_ABORT = 3
_CMD_SEND_MOTOR_CONFIG = 9
_CMD_READ_DIG_PORT = 15
_CMD_SET_DIG_PORT_BITS = 16
_CMD_CLEAR_DIG_PORT_BITS = 17
_CMD_WRITE_DA_CHANNEL = 18
_CMD_READ_AD_CHANNEL = 20
_CMD_SEND_CONFIG = 22
_CMD_CONTROLLER_STATUS = 23
_CMD_RESET_CONTROLLER = 25
_CMD_GET_DIG_OUT_VALUE = 34
_CMD_GET_ANALOG_OUT_VALUE = 35
_CMD_SIGNAL_DIAGNOSTICS = 43
_CMD_READ_BARCODE_MSG = 46


@dataclass(frozen=True)
class ControllerInfo:
  device_index: int
  firmware_version: Tuple[int, int, int]
  uart_buffer_length: int


def channel_name_to_config_key(illumination: str) -> str:
  s = illumination.strip().lower()
  if "brightfield" in s:
    return "brightfield"
  if "far" in s:
    return "far_red"
  if "green" in s:
    return "green"
  if "red" in s:
    return "red"
  if "blue" in s:
    return "blue"
  return "brightfield"


class CeligoInstrument:
  """Unified Celigo hardware & simulator instrument controller."""

  def __init__(
    self,
    config: Optional[CeligoConfig] = None,
    use_simulator: Optional[bool] = None,
    usb_address: Optional[str] = None,
    lucam_sdk: Optional[str] = None,
    reply_timeout: float = 2.0,
    move_timeout: float = 30.0,
  ) -> None:
    self.config = config or CeligoConfig.factory_default()
    self.reply_timeout = reply_timeout
    self.move_timeout = move_timeout

    if use_simulator is None:
      has_ftdi = bool(list_ftdi_devices())
      use_simulator = not has_ftdi
    self.is_simulated = bool(use_simulator)
    self.world = VirtualCeligoWorld(self.config) if self.is_simulated else None

    if self.is_simulated:
      assert self.world is not None
      self.io: SerialTransport = VirtualFTDIController(self.world)
      self.camera: CameraBackend = SimulatedCameraBackend(self.world)
    else:
      self.io = LibFTDITransport(usb_address=usb_address)
      if self.config.camera_backend_preference == "avt_pike":
        self.camera = AVTPikeCameraBackend()
      else:
        try:
          cam = LumeneraCameraBackend(sdk_library=lucam_sdk)
          cam._load_lib()
          self.camera = cam
        except Exception:
          self.camera = AVTPikeCameraBackend()

    self._cmd_lock = asyncio.Lock()
    self._seq = 1
    self._connected = False
    self.controller_info: Optional[ControllerInfo] = None
    self.motor_controller = MotorController(self)
    self.galvo = Galvo(self)

    hw = self.config.hardware
    self.x_axis = LinearAxis(self.motor_controller, "x", hw.x_axis)
    self.y_axis = LinearAxis(self.motor_controller, "y", hw.y_axis)
    self.z_axis = LinearAxis(self.motor_controller, "z", hw.z_axis)
    self.dichroic_filter = FilterWheel(self.motor_controller, "dichroic_filter", hw.dichroic_filter_wheel)

    self.plate_profile: PlateProfile = PLATE_PROFILE_BY_NAME["96-Well Nexcelom3D ULA-96U Plate"]
    self.plate_alignment_offset_mm: Tuple[float, float] = (0.0, 0.0)
    self.plate_alignment_theta_rad: float = 0.0
    self.registered_z_mm: float = self.config.calibration.calibrated_z_position
    self.focus_offsets_mm: Dict[str, float] = {}
    self.flat_field_dark: Dict[str, np.ndarray] = {}
    self.flat_field_gain: Dict[str, np.ndarray] = {}
    self.current_channel: Optional[str] = None
    self._abort_requested = False
    self._software_downsample = 1

  @property
  def controller_firmware_version(self) -> Optional[Tuple[int, int, int]]:
    return None if self.controller_info is None else self.controller_info.firmware_version

  @property
  def is_connected(self) -> bool:
    return self._connected

  def set_plate_profile(self, profile: PlateProfile, time_day: float = 0.0) -> None:
    self.plate_profile = profile
    self.plate_alignment_offset_mm = (0.0, 0.0)
    self.plate_alignment_theta_rad = 0.0
    if self.world is not None:
      self.world.set_plate_profile(profile, time_day=time_day)

  def coordinate_systems(self, reference_point_mm: Tuple[float, float] = (0.0, 0.0), binning: int = 1) -> CoordinateSystems:
    return CoordinateSystems.from_config(
      self.config.calibration,
      self.config.hardware_defaults,
      reference_point_mm=reference_point_mm,
      binning_divisor=float(binning),
      plate_alignment_offset_mm=self.plate_alignment_offset_mm,
      plate_alignment_theta_rad=self.plate_alignment_theta_rad,
    )

  # -- Lifecycle & Packet Layer ----------------------------------------------

  async def setup(self) -> None:
    await self.io.setup()
    await self.io.set_baudrate(230400)
    await self.io.set_line_property(8, 0, 0)
    await self.io.set_latency_timer(2)
    await self.io.usb_purge_rx_buffer()
    await self.io.usb_purge_tx_buffer()
    await self.send_command(_CMD_ABORT)
    resp = await self.send_command(_CMD_SEND_CONFIG)
    validate_payload_length(resp, 10, "SEND_CONFIG")
    dev_idx, fw_int, buf_len = struct.unpack_from(">hii", resp, 0)
    self.controller_info = ControllerInfo(
      dev_idx, ((fw_int >> 16) & 0xFF, (fw_int >> 8) & 0xFF, fw_int & 0xFF), buf_len
    )
    await self.turn_off_illumination()
    for ax in (self.x_axis, self.y_axis, self.z_axis, self.dichroic_filter):
      await ax._initialize()
    await self.galvo._initialize()
    await self.camera.setup()
    await self.camera.set_frame_format(
      self.config.calibration.image_width_pixels,
      self.config.calibration.image_height_pixels,
      binning=1,
    )
    await self.home_all()
    self._connected = True

  async def stop(self) -> None:
    with contextlib.suppress(Exception):
      await self.turn_off_illumination()
    with contextlib.suppress(Exception):
      await self.camera.stop()
    with contextlib.suppress(Exception):
      await self.io.stop()
    self._connected = False

  async def home_all(self) -> None:
    await self.turn_off_illumination()
    await self.z_axis.home()
    await self.x_axis.home()
    await self.y_axis.home()
    await self.dichroic_filter.home()

  async def _read_exact(self, n: int, timeout: float) -> bytes:
    chunks = []
    rem = n
    dl = time.monotonic() + timeout
    while rem > 0:
      c = await self.io.read(rem)
      if c:
        chunks.append(c)
        rem -= len(c)
        continue
      if time.monotonic() >= dl:
        break
      await asyncio.sleep(0.001)
    out = b"".join(chunks)
    if len(out) != n:
      raise CeligoError(f"Short read: expected {n}, got {len(out)}")
    return out

  async def send_command(
    self,
    opcode: int,
    payload: bytes = b"",
    retries: int = 3,
    reply_timeout: Optional[float] = None,
  ) -> bytes:
    timeout = reply_timeout or self.reply_timeout
    async with self._cmd_lock:
      self._seq += 1
      seq = self._seq
      pkt = build_command_packet(opcode, seq, payload)
      for attempt in range(retries):
        await self.io.write(pkt)
        hdr = await self._read_exact(RX_HEADER_SIZE, timeout)
        ack, echo_op = hdr[0], hdr[1]
        echo_seq, plen = struct.unpack_from(">ii", hdr, 2)
        if (hdr[10], hdr[11]) != fletcher16(hdr, 10):
          if attempt < retries - 1:
            continue
          raise CeligoError("Response Fletcher-16 checksum error")
        if ack != ACK_OK:
          if ack in ACK_RETRYABLE and attempt < retries - 1:
            continue
          raise CeligoError(f"Controller ack {ack} on opcode {opcode}", ack=ack)
        if echo_op != opcode or echo_seq != seq:
          raise CeligoError(f"Protocol mismatch op={echo_op}/{opcode} seq={echo_seq}/{seq}")
        return await self._read_exact(plen, timeout) if plen > 0 else b""
    raise CeligoError("Command failed after retries")

  # -- Drawer, Motion & Well Navigation --------------------------------------

  def set_stage_motion_mode(self, mode: StageMotionMode) -> None:
    self.x_axis.set_motion_mode(mode)
    self.y_axis.set_motion_mode(mode)

  async def open_drawer(self) -> None:
    """Eject plate carrier to front loading station (User Guide Chapter 3 & 10)."""
    await self.turn_off_illumination()
    await self.z_axis.move_to(self.z_axis.config.min_position)
    await self.y_axis.move_to(self.y_axis.config.min_position)
    await self.x_axis.move_relative_to_limit(-10000, self.x_axis.config.loading_current_percentage)
    await self.y_axis.move_relative_to_limit(10000, self.y_axis.config.loading_current_percentage)
    self.plate_alignment_offset_mm = (0.0, 0.0)
    self.plate_alignment_theta_rad = 0.0

  async def close_drawer(self, well_name: str = "A1") -> None:
    await self.turn_off_illumination()
    await self.z_axis.move_to(self.z_axis.config.min_position)
    await self.move_to_well_center(well_name)

  async def move_to_well_center(self, well_name: str, retract_z: bool = False) -> Tuple[float, float]:
    r, c = self.plate_profile.parse_well_name(well_name)
    sx_sample, sy_sample = self.plate_profile.well_center_sample_mm(r, c)
    sx, sy = self.coordinate_systems().sample_mm_to_stage_mm(sx_sample, sy_sample)
    if retract_z:
      await self.z_axis.move_to(self.z_axis.config.min_position)
    x_clamped = max(self.x_axis.config.min_position, min(self.x_axis.config.max_position, sx))
    y_clamped = max(self.y_axis.config.min_position, min(self.y_axis.config.max_position, sy))
    ax = await self.x_axis.move_to(x_clamped)
    ay = await self.y_axis.move_to(y_clamped)
    return ax, ay

  # -- Illumination & Camera -------------------------------------------------

  async def turn_off_illumination(self) -> None:
    hw = self.config.hardware
    if hw.io:
      strobe = next((d for d in hw.io.digital_ios if d.io_name == "FLOnOff"), None)
      if strobe:
        op = _CMD_SET_DIG_PORT_BITS if strobe.invert else _CMD_CLEAR_DIG_PORT_BITS
        await self.send_command(op, struct.pack(">H", 1 << strobe.bit_index))
      for lio in hw.io.lighting_ios:
        if lio.enabled:
          await self.send_command(_CMD_WRITE_DA_CHANNEL, struct.pack(">HH", lio.channel, 0))
    self.current_channel = None

  async def select_channel(self, channel_key: str) -> None:
    ch = self.config.channels[channel_key]
    await self.turn_off_illumination()
    await self.dichroic_filter.move_to(ch.logical_filter)
    await self.galvo.home(logical_filter=ch.logical_filter)
    if ch.bit_value is not None and self.config.hardware.io:
      for name, bit_pos in (("FLBit0", 1), ("FLBit1", 0)):
        dio = next((d for d in self.config.hardware.io.digital_ios if d.io_name == name), None)
        if dio:
          high = bool((ch.bit_value >> bit_pos) & 1) != dio.invert
          op = _CMD_SET_DIG_PORT_BITS if high else _CMD_CLEAR_DIG_PORT_BITS
          await self.send_command(op, struct.pack(">H", 1 << dio.bit_index))
    self.current_channel = channel_key

  async def set_illumination_enabled(self, enabled: bool, intensity_percent: Optional[float] = None) -> None:
    if not enabled or self.current_channel is None:
      await self.turn_off_illumination()
      return
    ch = self.config.channels[self.current_channel]
    hw = self.config.hardware
    lio = next(l for l in hw.io.lighting_ios if l.io_name == ch.lighting_io_name)
    pct = ch.intensity_percent if intensity_percent is None else intensity_percent
    cnt = round(max(0.0, min(1.0, pct / 100.0)) * 4095)
    await self.send_command(_CMD_WRITE_DA_CHANNEL, struct.pack(">HH", lio.channel, cnt))
    if ch.strobe:
      strobe = next((d for d in hw.io.digital_ios if d.io_name == "FLOnOff"), None)
      if strobe:
        op = _CMD_CLEAR_DIG_PORT_BITS if strobe.invert else _CMD_SET_DIG_PORT_BITS
        await self.send_command(op, struct.pack(">H", 1 << strobe.bit_index))

  async def set_acquisition_resolution(self, um_per_pixel: int) -> None:
    """Configure 1 (2048x2048), 2 (1024x1024), 4 (512x512), or 8 (256x256) um/px resolution."""
    binning = max(1, min(8, int(um_per_pixel)))
    if binning not in (1, 2, 4, 8):
      binning = 2 if binning < 4 else (4 if binning < 8 else 8)
    w = self.config.calibration.image_width_pixels // binning
    h = self.config.calibration.image_height_pixels // binning
    if (self.camera.width, self.camera.height, self.camera.binning) != (w, h, binning):
      # Hardware cameras natively support 1x1 and 2x2; 4x4 and 8x8 use 2x2 + software downsample if needed
      hw_bin = min(2, binning) if not self.is_simulated else binning
      hw_w = self.config.calibration.image_width_pixels // hw_bin
      hw_h = self.config.calibration.image_height_pixels // hw_bin
      await self.camera.set_frame_format(hw_w, hw_h, binning=hw_bin)
      self._software_downsample = binning // hw_bin
    else:
      self._software_downsample = 1

  async def capture_raw_frame(
    self,
    exposure_ms: Optional[float] = None,
    gain: Optional[float] = None,
  ) -> CameraFrame:
    if exposure_ms is not None:
      await self.camera.set_exposure(exposure_ms)
    if gain is not None:
      await self.camera.set_gain(gain)
    frame = await self.camera.capture(flush_frames=1 if self.is_simulated else 2)
    ds = getattr(self, "_software_downsample", 1)
    if ds > 1:
      arr = frame.to_numpy()
      h, w = (arr.shape[0] // ds) * ds, (arr.shape[1] // ds) * ds
      blocks = arr[:h, :w].reshape(h // ds, ds, w // ds, ds)
      # Average for brightfield, additive (clamped) for fluorescence (User Guide p. 50)
      if self.current_channel in (None, "brightfield"):
        binned = blocks.mean(axis=(1, 3)).astype(arr.dtype)
      else:
        max_v = 65535 if frame.bit_depth > 8 else 255
        binned = np.clip(blocks.sum(axis=(1, 3)), 0, max_v).astype(arr.dtype)
      return CameraFrame(
        data=binned.tobytes(),
        width=binned.shape[1],
        height=binned.shape[0],
        bit_depth=frame.bit_depth,
        exposure_ms=frame.exposure_ms,
        gain=frame.gain,
        captured_at=frame.captured_at,
        binning=frame.binning * ds,
      )
    return frame

  # -- Auto Exposure / Gain (Section 6.7.1) ----------------------------------

  async def auto_calc_exposure_gain(
    self,
    channel_key: str,
    priority: str = "Auto Exposure, Gain if necessary",
    target_mean: float = 138.0,
  ) -> Tuple[int, float]:
    """Compute optimal exposure_us and gain targeting 125-150 (BF) or 125-175 objects (FL)."""
    is_bf = channel_key == "brightfield"
    exp_candidates_ms = [0.4, 0.8, 1.2, 2.0, 4.0, 8.0] if is_bf else [15.0, 35.0, 60.0, 120.0, 250.0]
    gain_candidates = [1.0, 1.5, 2.2, 3.0]
    best_exp, best_gain, best_err = exp_candidates_ms[1], 1.0, float("inf")

    if priority == "Auto Gain Only":
      exp_candidates_ms = [max(0.5, self.camera.exposure_ms)]
    elif priority == "Auto Exposure Only":
      gain_candidates = [max(1.0, self.camera.gain)]

    order = (
      [(e, g) for g in gain_candidates for e in exp_candidates_ms]
      if priority.startswith("Auto Exposure")
      else [(e, g) for e in exp_candidates_ms for g in gain_candidates]
    )
    for exp_ms, g in order:
      f = await self.capture_raw_frame(exposure_ms=exp_ms, gain=g)
      arr = f.to_numpy()
      metric = float(np.mean(arr)) if is_bf else float(np.percentile(arr, 98.5))
      err = abs(metric - target_mean)
      sat_frac = float(np.mean(arr >= 250))
      if sat_frac < 0.02 and err < best_err:
        best_err = err
        best_exp, best_gain = exp_ms, g
      if sat_frac < 0.01 and (120.0 <= metric <= 165.0):
        return round(exp_ms * 1000), g
    return round(best_exp * 1000), best_gain

  # -- Focus Algorithms (Section 6.7.4) --------------------------------------

  async def hardware_auto_focus(self, center_z_mm: Optional[float] = None) -> float:
    """Measure plate bottom position using the HWAF reflection signal (ADC channel 1)."""
    hwaf_lio = next((l for l in self.config.hardware.io.lighting_ios if l.io_name == "eHWAFIntensity"), None)
    if hwaf_lio:
      await self.send_command(_CMD_WRITE_DA_CHANNEL, struct.pack(">HH", hwaf_lio.channel, 3200))
    try:
      z0 = center_z_mm if center_z_mm is not None else self.config.calibration.calibrated_z_position
      zs = np.linspace(max(self.z_axis.config.min_position, z0 - 0.18), min(self.z_axis.config.max_position, z0 + 0.18), 15)
      best_z, best_sig = z0, -1.0
      for z in zs:
        await self.z_axis.move_to(float(z))
        resp = await self.send_command(_CMD_READ_AD_CHANNEL, struct.pack(">H", 1))
        sig = float(struct.unpack_from(">H", resp, 0)[0])
        if sig > best_sig:
          best_sig = sig
          best_z = float(z)
      # Bottom offset calibration -> cell focal plane is ~0.045 mm above reflection peak
      target_z = min(self.z_axis.config.max_position, best_z + 0.045)
      await self.z_axis.move_to(target_z)
      return target_z
    finally:
      if hwaf_lio:
        await self.send_command(_CMD_WRITE_DA_CHANNEL, struct.pack(">HH", hwaf_lio.channel, 0))

  async def autofocus_image(
    self,
    channel: str = "brightfield",
    focus_mode: str = "Fine",
    target_plane: str = "Bright Focus",
    center_z_mm: Optional[float] = None,
  ) -> Tuple[float, float, List[Tuple[float, float]]]:
    """Execute image-based autofocus supporting all 8 Celigo Focus Modes & Target Planes."""
    spec = FOCUS_MODES.get(focus_mode, FOCUS_MODES["Fine"])
    z0 = center_z_mm if center_z_mm is not None else self.registered_z_mm
    half_mm = (spec.max_z_range_um / 2.0) / 1000.0
    z_lo = max(self.z_axis.config.min_position, z0 - half_mm)
    z_hi = min(self.z_axis.config.max_position, z0 + half_mm)

    await self.select_channel(channel)
    await self.set_illumination_enabled(True)
    samples: List[Tuple[float, float]] = []
    try:
      n_coarse = max(5, spec.total_positions // (2 if spec.algorithms >= 2 else 1))
      coarse_zs = np.linspace(z_lo, z_hi, n_coarse)
      for z in coarse_zs:
        await self.z_axis.move_to(float(z))
        img = (await self.capture_raw_frame()).to_numpy()
        score = compute_focus_score(img, target_plane=target_plane if channel == "brightfield" else "Best Contrast")
        samples.append((float(z), score))
      best_coarse_z = max(samples, key=lambda item: item[1])[0]

      if spec.algorithms >= 2:
        step = (z_hi - z_lo) / max(1, n_coarse - 1)
        fine_zs = np.linspace(
          max(self.z_axis.config.min_position, best_coarse_z - step),
          min(self.z_axis.config.max_position, best_coarse_z + step),
          max(5, spec.total_positions - n_coarse),
        )
        for z in fine_zs:
          await self.z_axis.move_to(float(z))
          img = (await self.capture_raw_frame()).to_numpy()
          score = compute_focus_score(img, target_plane=target_plane if channel == "brightfield" else "Best Contrast")
          samples.append((float(z), score))

      best_z, best_score = max(samples, key=lambda item: item[1])
      await self.z_axis.move_to(best_z)
      return best_z, best_score, sorted(samples, key=lambda item: item[0])
    finally:
      await self.turn_off_illumination()

  # -- Full Scan Execution ---------------------------------------------------

  def abort_scan(self) -> None:
    self._abort_requested = True

  async def run_scan(
    self,
    settings: ScanAcquisitionSettings,
    on_progress: Optional[Callable[[int, int, str, Optional[np.ndarray]], Awaitable[None]]] = None,
    on_well_complete: Optional[Callable[[str, Dict[int, np.ndarray], Dict[int, List[np.ndarray]], float], Awaitable[None]]] = None,
  ) -> None:
    """Execute a full Celigo plate scan matching Section 6 workflow."""
    self._abort_requested = False
    wells = settings.selected_wells or self.plate_profile.all_well_names()

    # Stage motion & settling time (Section 6.7.2)
    self.set_stage_motion_mode("Smooth" if settings.motion.stage_motion == "Smooth" else "Fast")
    if settings.motion.settling_time_minutes > 0:
      await asyncio.sleep(min(5.0, settings.motion.settling_time_minutes * 60.0))

    # Pre-scan Plate Alignment Setup (Section 6.7.3)
    if settings.motion.plate_alignment_type in ("Single Well", "Four Wells") and self.plate_profile.supports_plate_alignment:
      ref_w = settings.focus.registered_well or wells[0]
      off, theta = await calibrate_plate_alignment(
        self, self.plate_profile, mode=settings.motion.plate_alignment_type, well_name=ref_w
      )
      self.plate_alignment_offset_mm = off
      self.plate_alignment_theta_rad = theta

    # Resolution (1 or 2 um/px, applies across channels per Section 6.7.1.1)
    acq_um = settings.channels[0].acquisition_resolution_um if settings.channels else 1
    await self.set_acquisition_resolution(acq_um)

    coords = self.coordinate_systems()
    fov_plan = plan_well_fovs(
      self.plate_profile,
      wells,
      coords,
      self.config.calibration,
      self.config.navigation,
      sampling_fovs=settings.sampling_fovs,
      selected_fov_indices=settings.selected_fov_indices,
      off_axis=settings.off_axis,
    )

    # Group FOVs by well
    fovs_by_well: Dict[str, List[PlannedFOV]] = {}
    for pf in fov_plan:
      fovs_by_well.setdefault(pf.well_name, []).append(pf)

    total_steps = len(fovs_by_well) * len(settings.channels)
    step_done = 0
    current_block_idx = -1
    base_z = settings.focus.registered_z_mm or self.plate_profile.load_z_mm or self.registered_z_mm
    aeag_cached: Dict[int, Tuple[int, float]] = {}

    for well_name in wells:
      if self._abort_requested:
        break
      well_fovs = fovs_by_well.get(well_name, [])
      if not well_fovs:
        continue

      # Focus for this well according to Focus Type (Section 6.7.4)
      well_z = base_z
      r, c = self.plate_profile.parse_well_name(well_name)
      wx_mm, wy_mm = self.plate_profile.well_center_sample_mm(r, c)
      if settings.focus.focus_type == "Plate Map" and self.plate_profile.name in self.config.plate_focus_maps:
        well_z = self.config.plate_focus_maps[self.plate_profile.name].predict_z(wx_mm, wy_mm)
      elif settings.focus.focus_type == "Hardware Auto Focus":
        await self.move_to_well_center(well_name)
        well_z = await self.hardware_auto_focus(center_z_mm=base_z)
      elif settings.focus.focus_type == "Image Based Auto Focus":
        await self.move_to_well_center(well_name)
        foc_ch = (
          channel_name_to_config_key(settings.focus.separate_focus_illumination)
          if settings.focus.separate_focus_channel
          else channel_name_to_config_key(settings.channels[0].illumination)
        )
        well_z, _, _ = await self.autofocus_image(
          channel=foc_ch,
          focus_mode=settings.focus.focus_mode,
          target_plane=settings.focus.target_focal_plane,
          center_z_mm=base_z,
        )

      stitched_by_ch: Dict[int, np.ndarray] = {}
      fov_tiles_by_ch: Dict[int, List[np.ndarray]] = {}

      for ch_idx, ch_cfg in enumerate(settings.channels):
        if self._abort_requested:
          break
        ch_key = channel_name_to_config_key(ch_cfg.illumination)
        ch_meta = self.config.channels[ch_key]
        z_target = well_z + ch_meta.z_offset_to_brightfield_mm + (ch_cfg.focus_offset_um / 1000.0)
        z_target = max(self.z_axis.config.min_position, min(self.z_axis.config.max_position, z_target))
        await self.z_axis.move_to(z_target)
        await self.select_channel(ch_key)
        await self.set_illumination_enabled(True)

        # Exposure / Gain
        exp_ms = max(0.05, ch_cfg.exposure_us / 1000.0)
        gain = ch_cfg.gain
        if ch_cfg.channel_type == "Auto Exposure/Gain Channel":
          if ch_cfg.aeag_frequency == "Once for the Sample" and ch_idx in aeag_cached:
            exp_us_auto, gain = aeag_cached[ch_idx]
            exp_ms = exp_us_auto / 1000.0
          else:
            exp_us_auto, gain = await self.auto_calc_exposure_gain(ch_key, priority=ch_cfg.aeag_priority)
            exp_ms = exp_us_auto / 1000.0
            aeag_cached[ch_idx] = (exp_us_auto, gain)

        tiles: List[np.ndarray] = []
        positions_px: List[Tuple[float, float]] = []
        eff_um = self.config.calibration.microns_per_pixel_x * (acq_um if acq_um in (1, 2, 4, 8) else 1)

        try:
          for pf in well_fovs:
            if self._abort_requested:
              break
            if pf.block_index != current_block_idx:
              await self.x_axis.move_to(max(self.x_axis.config.min_position, min(self.x_axis.config.max_position, pf.stage_x_mm)))
              await self.y_axis.move_to(max(self.y_axis.config.min_position, min(self.y_axis.config.max_position, pf.stage_y_mm)))
              current_block_idx = pf.block_index
            gx, gy = self.galvo.voltages_for_offset(ch_meta.logical_filter, (pf.galvo_offset_x_mm, pf.galvo_offset_y_mm))
            await self.galvo.move_both(gx, gy)
            frame = await self.capture_raw_frame(exposure_ms=exp_ms, gain=gain)
            arr = frame.to_numpy()
            if ch_key in self.flat_field_gain:
              arr = apply_flat_field(arr, self.flat_field_dark.get(ch_key), self.flat_field_gain[ch_key])
            tiles.append(arr)
            # Relative pixel center of this tile inside well
            px = (pf.sample_x_mm - wx_mm) * 1000.0 / eff_um
            py = (pf.sample_y_mm - wy_mm) * 1000.0 / eff_um
            positions_px.append((px, py))
        finally:
          await self.turn_off_illumination()

        fov_tiles_by_ch[ch_idx] = tiles
        if tiles:
          stitched = stitch_well_fovs(tiles, positions_px, refine_phase_corr=(len(tiles) > 1 and len(tiles) <= 16))
          stitched_by_ch[ch_idx] = stitched
        step_done += 1
        if on_progress:
          await on_progress(step_done, total_steps, f"{well_name} · {ch_cfg.channel_name}", stitched_by_ch.get(ch_idx))

      if on_well_complete and stitched_by_ch:
        await on_well_complete(well_name, stitched_by_ch, fov_tiles_by_ch, well_z)

  async def capture_stitched_well(
    self,
    profile: PlateProfile,
    well_name: str,
    channel: str = "brightfield",
    binning: int = 2,
  ) -> np.ndarray:
    """Quick single-well full stitched capture (used by Plate Alignment Setup)."""
    await self.set_acquisition_resolution(binning)
    coords = self.coordinate_systems()
    r, c = profile.parse_well_name(well_name)
    wx, wy = profile.well_center_sample_mm(r, c)
    fovs = plan_well_fovs(profile, [well_name], coords, self.config.calibration, self.config.navigation)
    eff_um = self.config.calibration.microns_per_pixel_x * binning
    ch_meta = self.config.channels[channel]
    await self.select_channel(channel)
    await self.set_illumination_enabled(True)
    tiles, pos = [], []
    last_b = -1
    try:
      for pf in fovs:
        if pf.block_index != last_b:
          await self.x_axis.move_to(max(self.x_axis.config.min_position, min(self.x_axis.config.max_position, pf.stage_x_mm)))
          await self.y_axis.move_to(max(self.y_axis.config.min_position, min(self.y_axis.config.max_position, pf.stage_y_mm)))
          last_b = pf.block_index
        gx, gy = self.galvo.voltages_for_offset(ch_meta.logical_filter, (pf.galvo_offset_x_mm, pf.galvo_offset_y_mm))
        await self.galvo.move_both(gx, gy)
        tiles.append((await self.capture_raw_frame()).to_numpy())
        pos.append(((pf.sample_x_mm - wx) * 1000.0 / eff_um, (pf.sample_y_mm - wy) * 1000.0 / eff_um))
    finally:
      await self.turn_off_illumination()
    return stitch_well_fovs(tiles, pos, refine_phase_corr=False)

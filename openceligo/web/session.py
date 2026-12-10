"""Stateful workbench session tying CeligoInstrument, CeligoDatabase, Analysis, Gating, and Exports."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
from PIL import Image, ImageDraw

from openceligo.analysis.exports import (
  export_ice_or_acs,
  export_image_array,
  export_object_level_csv,
  export_object_level_fcs,
  export_well_level_csv,
)
from openceligo.analysis.features import WellAnalysisResult, analyze_well
from openceligo.analysis.gating import evaluate_classification, population_statistics
from openceligo.analysis.reporting import fit_growth_curve
from openceligo.core.database import CeligoDatabase
from openceligo.core.models import (
  APPLICATION_CATALOG,
  ASSAY_PRESETS,
  AnalysisSettings,
  ChannelAcquisitionConfig,
  ClassificationSettings,
  ExperimentRecord,
  ExportOptions,
  GateSpec,
  IdentificationSettings,
  PlotSpec,
  PopulationSpec,
  PreFilteringSettings,
  ProjectRecord,
  ScanAcquisitionSettings,
  application_default_channels,
  dataclass_from_dict,
)
from openceligo.core.plate_profiles import DEFAULT_PLATE_PROFILES, PLATE_CATEGORIES, PlateProfile
from openceligo.hardware.calibration import (
  calibrate_flat_field,
  calibrate_galvo_polynomial,
  calibrate_plate_alignment,
  calibrate_plate_focus_map,
  discover_attached_hardware,
)
from openceligo.hardware.config import CeligoConfig
from openceligo.hardware.instrument import CeligoInstrument, channel_name_to_config_key
from openceligo.hardware.navigation import well_fov_grid_shape


class AsyncRunner:
  """Dedicated background asyncio event loop thread for non-blocking hardware coroutines."""

  def __init__(self) -> None:
    self._loop = asyncio.new_event_loop()
    self._thread = threading.Thread(target=self._run, name="openceligo-hw-loop", daemon=True)
    self._thread.start()

  def _run(self) -> None:
    asyncio.set_event_loop(self._loop)
    self._loop.run_forever()

  def run(self, coro) -> Any:
    fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
    return fut.result(timeout=120.0)

  def submit(self, coro):
    return asyncio.run_coroutine_threadsafe(coro, self._loop)


def _hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
  s = hex_color.strip().lstrip("#")
  if len(s) != 6:
    return (255, 255, 255)
  return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def render_composite_png(
  channels: List[Dict[str, Any]],
  label_mask: Optional[np.ndarray] = None,
  well_mask: Optional[np.ndarray] = None,
  objects: Optional[List[Dict[str, Any]]] = None,
  overlays_cfg: Optional[Dict[str, Any]] = None,
  selected_object_id: Optional[int] = None,
  max_dim: int = 1024,
) -> bytes:
  """Composite multi-channel grayscale images + pseudo-color + segmentation overlays into PNG bytes."""
  if not channels:
    blank = np.full((256, 256, 3), 245, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(blank).save(buf, format="PNG")
    return buf.getvalue()

  ref = channels[0]["array"]
  h, w = ref.shape[:2]
  scale = 1.0
  if max(h, w) > max_dim:
    scale = max_dim / max(h, w)
  th, tw = max(1, int(round(h * scale))), max(1, int(round(w * scale)))

  def resize_arr(arr: np.ndarray, nearest: bool = False) -> np.ndarray:
    if arr.shape[:2] == (th, tw):
      return arr
    yy = np.clip((np.arange(th) * arr.shape[0]) // th, 0, arr.shape[0] - 1)
    xx = np.clip((np.arange(tw) * arr.shape[1]) // tw, 0, arr.shape[1] - 1)
    return arr[yy[:, None], xx[None, :]]

  # Determine whether brightfield is active (acts as luminance base) or pure fluorescence
  bf_layers = [c for c in channels if c.get("visible", True) and c.get("is_brightfield", False)]
  fl_layers = [c for c in channels if c.get("visible", True) and not c.get("is_brightfield", False)]

  canvas = np.zeros((th, tw, 3), dtype=np.float32)
  if bf_layers:
    layer = bf_layers[0]
    arr = resize_arr(layer["array"]).astype(np.float32)
    if layer["array"].dtype == np.uint16:
      arr /= 256.0
    gain = float(layer.get("gain", 1.0))
    bg_sub = float(layer.get("background_sub", 0.0))
    arr = np.clip((arr - bg_sub) * gain, 0, 255)
    r, g, b = _hex_to_rgb(layer.get("color", "#FFFFFF"))
    canvas[:, :, 0] += arr * (r / 255.0)
    canvas[:, :, 1] += arr * (g / 255.0)
    canvas[:, :, 2] += arr * (b / 255.0)
  elif not fl_layers:
    canvas[:, :, :] = 248.0  # Light mode neutral background when all channels off

  for layer in fl_layers:
    arr = resize_arr(layer["array"]).astype(np.float32)
    if layer["array"].dtype == np.uint16:
      arr /= 256.0
    gain = float(layer.get("gain", 1.0))
    bg_sub = float(layer.get("background_sub", 0.0))
    arr = np.clip((arr - bg_sub) * gain, 0, 255)
    r, g, b = _hex_to_rgb(layer.get("color", "#22C55E"))
    canvas[:, :, 0] += arr * (r / 255.0)
    canvas[:, :, 1] += arr * (g / 255.0)
    canvas[:, :, 2] += arr * (b / 255.0)

  rgb = np.clip(canvas, 0, 255).astype(np.uint8)

  # Well mask boundary circle overlay
  ov = overlays_cfg or {}
  if well_mask is not None and ov.get("show_well_mask", False):
    wm = resize_arr(well_mask.astype(np.uint8)) > 0
    edge = wm ^ (np.roll(wm, 1, axis=0) & np.roll(wm, -1, axis=0) & np.roll(wm, 1, axis=1) & np.roll(wm, -1, axis=1))
    col = _hex_to_rgb(ov.get("well_mask_color", "#1D4ED8"))
    rgb[edge] = col

  # Segmentation / Class Graphic Overlays (Outline / Dot / Cross-Hair)
  if label_mask is not None and ov.get("show_objects", True):
    lm = resize_arr(label_mask, nearest=True)
    mode = ov.get("display_mode", "Outline Mode")
    class_colors = ov.get("object_colors", {})
    default_col = _hex_to_rgb(ov.get("default_color", "#16A34A"))

    if mode == "Outline Mode":
      fg = lm > 0
      inner = (
        fg
        & (np.roll(lm, 1, axis=0) == lm)
        & (np.roll(lm, -1, axis=0) == lm)
        & (np.roll(lm, 1, axis=1) == lm)
        & (np.roll(lm, -1, axis=1) == lm)
      )
      border = fg & (~inner)
      if class_colors:
        ys, xs = np.nonzero(border)
        for y_i, x_i in zip(ys, xs):
          oid = int(lm[y_i, x_i])
          rgb[y_i, x_i] = class_colors.get(oid, default_col)
      else:
        rgb[border] = default_col

  pil = Image.fromarray(rgb)
  draw = ImageDraw.Draw(pil)
  if label_mask is not None and objects and ov.get("show_objects", True):
    mode = ov.get("display_mode", "Outline Mode")
    class_colors = ov.get("object_colors", {})
    default_col = _hex_to_rgb(ov.get("default_color", "#16A34A"))
    if mode in ("Dot Mode", "Cross-Hair Mode"):
      for obj in objects:
        r0, c0, r1, c1 = obj.get("BBox", [0, 0, 0, 0])
        cy_px = int(((r0 + r1) / 2.0) * scale)
        cx_px = int(((c0 + c1) / 2.0) * scale)
        col = class_colors.get(obj["Object ID"], default_col)
        if mode == "Dot Mode":
          draw.ellipse([cx_px - 2, cy_px - 2, cx_px + 2, cy_px + 2], fill=col)
        else:
          draw.line([cx_px - 5, cy_px, cx_px + 5, cy_px], fill=col, width=1)
          draw.line([cx_px, cy_px - 5, cx_px, cy_px + 5], fill=col, width=1)

  if selected_object_id is not None and objects:
    for obj in objects:
      if obj["Object ID"] == selected_object_id:
        r0, c0, r1, c1 = obj.get("BBox", [0, 0, 0, 0])
        pad = 4
        draw.rectangle(
          [int(c0 * scale) - pad, int(r0 * scale) - pad, int(c1 * scale) + pad, int(r1 * scale) + pad],
          outline=(232, 74, 39),
          width=2,
        )
        break

  buf = io.BytesIO()
  pil.save(buf, format="PNG", compress_level=1)
  return buf.getvalue()


class CeligoWorkbenchSession:
  """Unified controller/database/analysis workbench state."""

  def __init__(self, data_dir: Optional[Path | str] = None, use_simulator: Optional[bool] = None) -> None:
    self.db = CeligoDatabase(data_dir)
    self.runner = AsyncRunner()

    cfg_json = self.db.configs_dir / "celigo_config.json"
    if cfg_json.exists():
      self.config = CeligoConfig.load_json(cfg_json)
    else:
      self.config = CeligoConfig.factory_default(magnification=3)

    self.instrument = CeligoInstrument(config=self.config, use_simulator=use_simulator)
    self.runner.run(self.instrument.setup())

    self.current_user: Optional[Dict[str, str]] = {"login_id": "Ladmin", "display_name": "Local Administrator", "role": "Admin"}
    self.active_plate_db_id: Optional[str] = None
    self.active_plate_id: Optional[str] = None
    self.active_plate_profile: PlateProfile = self.instrument.plate_profile
    self.active_scan_id: Optional[str] = None
    self.active_result_id: Optional[str] = None
    self.active_experiment_name: str = "Untitled Experiment"
    self.active_well: str = "A1"

    self.scan_settings = ScanAcquisitionSettings(selected_wells=["B2", "B3", "B4", "B5", "C2", "C3", "C4", "C5"])
    self.analysis_settings = AnalysisSettings()
    self.classification_settings = ClassificationSettings()
    self.analysis_by_well: Dict[str, WellAnalysisResult] = {}
    self.channel_display_prefs: Dict[str, Dict[str, Any]] = {}

    self.scan_progress = {"running": False, "done": 0, "total": 0, "message": "Idle", "percent": 0}
    self.analysis_progress = {"running": False, "done": 0, "total": 0, "message": "Idle", "percent": 0}
    self.batch_progress = {"running": False, "done": 0, "total": 0, "state": "Idle", "items": []}
    self.automation_active = False
    self._live_frame: Optional[np.ndarray] = None

  def shutdown(self) -> None:
    try:
      self.runner.run(self.instrument.stop())
    finally:
      self.db.close()

  def state_snapshot(self) -> Dict[str, Any]:
    return {
      "user": self.current_user,
      "instrument": {
        "mode": "Simulated" if self.instrument.is_simulated else "Hardware",
        "connected": self.instrument.is_connected,
        "camera": self.instrument.camera.backend_name,
        "z_mm": round(self.runner.run(self.instrument.z_axis.request_position()), 4),
        "x_mm": round(self.runner.run(self.instrument.x_axis.request_position()), 3),
        "y_mm": round(self.runner.run(self.instrument.y_axis.request_position()), 3),
        "registered_z_mm": round(self.instrument.registered_z_mm, 4),
        "alignment_offset_mm": [round(v, 4) for v in self.instrument.plate_alignment_offset_mm],
        "alignment_theta_rad": round(self.instrument.plate_alignment_theta_rad, 6),
        "has_flat_field": list(self.instrument.flat_field_gain.keys()),
      },
      "active": {
        "plate_db_id": self.active_plate_db_id,
        "plate_id": self.active_plate_id,
        "plate_profile": asdict(self.active_plate_profile),
        "scan_id": self.active_scan_id,
        "result_id": self.active_result_id,
        "experiment_name": self.active_experiment_name,
        "well": self.active_well,
      },
      "scan_settings": asdict(self.scan_settings),
      "analysis_settings": asdict(self.analysis_settings),
      "classification_settings": asdict(self.classification_settings),
      "scan_progress": self.scan_progress,
      "analysis_progress": self.analysis_progress,
      "batch_progress": self.batch_progress,
      "automation_active": self.automation_active,
      "applications": APPLICATION_CATALOG,
      "assay_presets": ASSAY_PRESETS,
      "plate_categories": PLATE_CATEGORIES,
      "plate_profiles": [asdict(p) for p in DEFAULT_PLATE_PROFILES + self.db.list_custom_plate_profiles()],
      "folders": self.db.list_folders(),
    }

  def apply_assay_preset(self, preset_name: str) -> Dict[str, Any]:
    """Configure scan & analysis parameters for a Celigo Applications Guide reagent/assay preset."""
    preset = ASSAY_PRESETS[preset_name]
    self.scan_settings.application_suite = preset["suite"]
    self.scan_settings.application_name = preset["app"]
    self.scan_settings.motion.stage_motion = preset["motion"]
    res_um = int(preset["resolution_um"])
    self.scan_settings.channels = [
      ChannelAcquisitionConfig(
        channel_name=ch["channel_name"],
        illumination=ch["illumination"],
        acquisition_resolution_um=res_um,
        exposure_us=int(ch["exposure_us"]),
        gain=float(ch["gain"]),
      )
      for ch in preset["channels"]
    ]
    id_map: Dict[str, IdentificationSettings] = {}
    pf_map: Dict[str, PreFilteringSettings] = {}
    for idx, ch in enumerate(preset["channels"]):
      cname = ch["channel_name"]
      is_bf = ch["illumination"] == "Brightfield"
      id_map[cname] = IdentificationSettings(
        channel_name=cname,
        algorithm=preset["algorithm"] if (idx == 0 or is_bf) else "Fluorescence",
        intensity_threshold=int(preset["thresh"]),
        precision="High",
        cell_diameter_px=int(preset["diameter"]),
        background_correction=True,
        separate_touching_objects=True,
      )
      pf_map[cname] = PreFilteringSettings(
        feature_type=cname,
        min_area_um2=float(preset["min_area_um2"]),
        max_area_um2=2000000.0,
      )
    self.analysis_settings.name = preset_name
    self.analysis_settings.identification_by_channel = id_map
    self.analysis_settings.prefiltering_by_feature = pf_map
    self.active_experiment_name = preset_name
    return {"preset": preset_name, "scan_settings": asdict(self.scan_settings), "analysis_settings": asdict(self.analysis_settings)}

  def pick_object_at_fraction(self, well_name: str, x_frac: float, y_frac: float) -> Optional[int]:
    """Bidirectional picking (Section 8.14.2): find Object ID clicked in well image."""
    res = self.analysis_by_well.get(well_name)
    if res is None and self.active_result_id:
      loaded = self.db.load_well_result(self.active_result_id, well_name)
      if loaded and loaded.get("label_mask") is not None:
        lm = loaded["label_mask"]
        py = max(0, min(lm.shape[0] - 1, int(y_frac * lm.shape[0])))
        px = max(0, min(lm.shape[1] - 1, int(x_frac * lm.shape[1])))
        oid = int(lm[py, px])
        return oid if oid > 0 else None
    if res is None or res.label_mask is None:
      return None
    lm = res.label_mask
    py = max(0, min(lm.shape[0] - 1, int(y_frac * lm.shape[0])))
    px = max(0, min(lm.shape[1] - 1, int(x_frac * lm.shape[1])))
    oid = int(lm[py, px])
    if oid > 0:
      return oid
    # Fallback: nearest bounding box center within 3%
    h, w = lm.shape[:2]
    tx, ty = x_frac * w, y_frac * h
    best_oid, best_d = None, 1e9
    for obj in res.objects:
      r0, c0, r1, c1 = obj.get("BBox", [0, 0, 0, 0])
      d = ((tx - (c0 + c1) / 2.0) ** 2 + (ty - (r0 + r1) / 2.0) ** 2) ** 0.5
      if d < best_d and d < max(h, w) * 0.04:
        best_d = d
        best_oid = int(obj["Object ID"])
    return best_oid

  def setup_focus_for_plate_profile(self, profile_name: str) -> Dict[str, Any]:
    """Appendix D Plate Profile Setup Focus: establish camera Load Position & HWAF Position."""
    prof = self.db.get_plate_profile(profile_name)
    self.instrument.set_plate_profile(prof)

    async def _run():
      await self.instrument.move_to_well_center(prof.well_name(0, 0))
      z_cam, _, _ = await self.instrument.autofocus_image(channel="brightfield", focus_mode="CoarseAndFine")
      z_hwaf = await self.instrument.hardware_auto_focus(center_z_mm=z_cam)
      return z_cam, z_hwaf

    z_cam, z_hwaf = self.runner.run(_run())
    updated = PlateProfile(**{**asdict(prof), "load_z_mm": round(z_cam, 4), "hwaf_z_mm": round(z_hwaf, 4)})
    self.db.save_custom_plate_profile(updated)
    return {"profile": updated.name, "load_z_mm": updated.load_z_mm, "hwaf_z_mm": updated.hwaf_z_mm}

  def generate_diagnostic_bundle(self) -> Path:
    """Section 1.6 Generate Diagnostic File for support/debugging."""
    rep = discover_attached_hardware()
    payload = {
      "generated_at": datetime.now().isoformat(timespec="seconds"),
      "user": self.current_user,
      "instrument": self.state_snapshot()["instrument"],
      "discovery": {
        "ftdi_devices": [asdict(d) for d in rep.ftdi_devices],
        "cameras": [asdict(c) for c in rep.cameras],
        "notes": rep.notes,
      },
      "calibration": asdict(self.config.calibration),
      "plates_count": len(self.db.list_plates()),
      "scans_count": len(self.db.list_scans()),
    }
    out = self.db.exports_dir / f"celigo_diagnostic_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(payload, indent=2))
    return out

  # -- Plate, Scan, Live Camera & Acquisition --------------------------------

  def load_plate(
    self,
    plate_id: str,
    profile_name: str,
    folder: str = "Ladmin",
    plate_desc: str = "",
    scan_desc: str = "",
    experiment_name: Optional[str] = None,
  ) -> Dict[str, Any]:
    prof = self.db.get_plate_profile(profile_name)
    self.active_plate_profile = prof
    self.instrument.set_plate_profile(prof)
    self.active_plate_db_id = self.db.get_or_create_plate(
      plate_id,
      prof.name,
      folder=folder,
      description=plate_desc,
      created_by=(self.current_user or {}).get("login_id", "Ladmin"),
    )
    self.active_plate_id = plate_id
    self.active_well = prof.well_name(0, 0)
    self.active_scan_id = None
    self.active_result_id = None
    self.analysis_by_well.clear()

    if experiment_name:
      for exp in self.db.list_experiments():
        if exp.name == experiment_name:
          self.scan_settings = exp.scan_settings
          self.analysis_settings = exp.analysis_settings
          self.classification_settings = exp.classification_settings
          self.active_experiment_name = exp.name
          break

    # Default well selection if empty
    if not self.scan_settings.selected_wells:
      self.scan_settings.selected_wells = prof.all_well_names()[: min(16, prof.wells)]

    self.runner.run(self.instrument.close_drawer(self.active_well))
    return {"plate_db_id": self.active_plate_db_id, "plate_id": plate_id, "well": self.active_well}

  def snap_live_view(
    self,
    well_name: str,
    channel_index: int = 0,
    fov_index: Optional[int] = None,
  ) -> Dict[str, Any]:
    self.active_well = well_name
    ch_cfg = self.scan_settings.channels[min(channel_index, len(self.scan_settings.channels) - 1)]
    ch_key = channel_name_to_config_key(ch_cfg.illumination)

    async def _snap() -> Tuple[np.ndarray, float]:
      await self.instrument.set_acquisition_resolution(ch_cfg.acquisition_resolution_um)
      await self.instrument.move_to_well_center(well_name)
      z_tgt = self.instrument.registered_z_mm + self.config.channels[ch_key].z_offset_to_brightfield_mm + ch_cfg.focus_offset_um / 1000.0
      z_tgt = max(self.instrument.z_axis.config.min_position, min(self.instrument.z_axis.config.max_position, z_tgt))
      await self.instrument.z_axis.move_to(z_tgt)
      await self.instrument.select_channel(ch_key)
      await self.instrument.set_illumination_enabled(True)
      try:
        if fov_index is not None:
          cols, rows = well_fov_grid_shape(self.active_plate_profile, self.scan_settings.sampling_fovs)
          r_i, c_i = divmod(fov_index, cols)
          um = self.config.calibration.microns_per_pixel_x * ch_cfg.acquisition_resolution_um
          step_mm = (self.instrument.camera.width * um / 1000.0) - 2.0 * self.config.navigation.frame_overlap_x_mm
          ox = (c_i - (cols - 1) / 2.0) * step_mm
          oy = (r_i - (rows - 1) / 2.0) * step_mm
          gx, gy = self.instrument.galvo.voltages_for_offset(self.config.channels[ch_key].logical_filter, (ox, oy))
          await self.instrument.galvo.move_both(gx, gy)
        f = await self.instrument.capture_raw_frame(exposure_ms=max(0.1, ch_cfg.exposure_us / 1000.0), gain=ch_cfg.gain)
        return f.to_numpy(), z_tgt
      finally:
        await self.instrument.turn_off_illumination()

    arr, z_cur = self.runner.run(_snap())
    self._live_frame = arr
    png = render_composite_png(
      [{"array": arr, "is_brightfield": (ch_key == "brightfield"), "color": "#FFFFFF", "gain": 1.0, "background_sub": 0.0}],
      max_dim=900,
    )
    return {
      "image_b64": base64.b64encode(png).decode("ascii"),
      "width": int(arr.shape[1]),
      "height": int(arr.shape[0]),
      "z_mm": round(z_cur, 4),
      "mean_intensity": round(float(np.mean(arr)), 1),
      "max_intensity": int(np.max(arr)),
      "um_per_pixel": round(self.config.calibration.microns_per_pixel_x * ch_cfg.acquisition_resolution_um, 4),
    }

  def move_z_and_snap(self, delta_mm: Optional[float] = None, absolute_z_mm: Optional[float] = None, channel_index: int = 0) -> Dict[str, Any]:
    cur_z = self.runner.run(self.instrument.z_axis.request_position())
    tgt = absolute_z_mm if absolute_z_mm is not None else (cur_z + (delta_mm or 0.0))
    tgt = max(self.instrument.z_axis.config.min_position, min(self.instrument.z_axis.config.max_position, tgt))
    self.instrument.registered_z_mm = tgt
    self.scan_settings.focus.registered_z_mm = tgt
    return self.snap_live_view(self.active_well, channel_index=channel_index)

  def run_autofocus_action(self, channel_index: int = 0, register: bool = True) -> Dict[str, Any]:
    ch_cfg = self.scan_settings.channels[min(channel_index, len(self.scan_settings.channels) - 1)]
    ch_key = channel_name_to_config_key(ch_cfg.illumination)
    foc = self.scan_settings.focus

    async def _af():
      await self.instrument.move_to_well_center(self.active_well)
      if foc.focus_type == "Hardware Auto Focus":
        z = await self.instrument.hardware_auto_focus(self.instrument.registered_z_mm)
        return z, 1.0, []
      return await self.instrument.autofocus_image(
        channel=ch_key,
        focus_mode=foc.focus_mode,
        target_plane=foc.target_focal_plane,
        center_z_mm=self.instrument.registered_z_mm,
      )

    best_z, best_score, curve = self.runner.run(_af())
    if register:
      self.instrument.registered_z_mm = best_z
      foc.registered_z_mm = best_z
      foc.registered_well = self.active_well
    else:
      # Channel focus offset relative to registered brightfield Z
      ch_cfg.focus_offset_um = round((best_z - self.instrument.registered_z_mm) * 1000.0, 2)
    snap = self.snap_live_view(self.active_well, channel_index=channel_index)
    snap["focus_z_mm"] = round(best_z, 4)
    snap["focus_score"] = round(best_score, 3)
    snap["focus_curve"] = [[round(z, 4), round(s, 3)] for z, s in curve]
    return snap

  def auto_calc_channel(self, channel_index: int = 0) -> Dict[str, Any]:
    ch_cfg = self.scan_settings.channels[min(channel_index, len(self.scan_settings.channels) - 1)]
    ch_key = channel_name_to_config_key(ch_cfg.illumination)

    async def _ae():
      await self.instrument.move_to_well_center(self.active_well)
      await self.instrument.select_channel(ch_key)
      await self.instrument.set_illumination_enabled(True)
      try:
        return await self.instrument.auto_calc_exposure_gain(ch_key)
      finally:
        await self.instrument.turn_off_illumination()

    exp_us, gain = self.runner.run(_ae())
    ch_cfg.exposure_us = exp_us
    ch_cfg.gain = round(gain, 2)
    snap = self.snap_live_view(self.active_well, channel_index=channel_index)
    snap["exposure_us"] = exp_us
    snap["gain"] = round(gain, 2)
    return snap

  def start_scan(self, description: str = "", simulated_day: float = 0.0) -> str:
    if self.active_plate_db_id is None:
      self.load_plate(f"Organoid_Plate_{datetime.now().strftime('%H%M%S')}", self.active_plate_profile.name)
    assert self.active_plate_db_id is not None

    if self.instrument.world is not None:
      self.instrument.world.set_plate_profile(self.active_plate_profile, time_day=simulated_day)

    scan_time = (datetime.now() + timedelta(days=simulated_day)).isoformat(timespec="seconds")
    compact = self.db.get_preference("acquisition_mode", "Compact") == "Compact"
    scan_id = self.db.create_scan(
      self.active_plate_db_id,
      self.scan_settings,
      scanned_by=(self.current_user or {}).get("login_id", "Ladmin"),
      description=description or f"Day {simulated_day:g}",
      image_format="Compact" if compact else "Raw",
      scan_time=scan_time,
    )
    self.active_scan_id = scan_id
    self.active_result_id = None
    self.analysis_by_well.clear()

    wells = self.scan_settings.selected_wells or self.active_plate_profile.all_well_names()
    total = len(wells) * len(self.scan_settings.channels)
    self.scan_progress = {"running": True, "done": 0, "total": total, "message": "Starting scan...", "percent": 0}

    async def _on_prog(done: int, tot: int, msg: str, _img: Optional[np.ndarray]) -> None:
      pct = int(round(done / max(1, tot) * 100))
      self.scan_progress = {"running": True, "done": done, "total": tot, "message": msg, "percent": pct}

    async def _on_well(wname: str, stitched_by_ch: Dict[int, np.ndarray], tiles_by_ch: Dict[int, List[np.ndarray]], z_mm: float) -> None:
      for ch_idx, arr in stitched_by_ch.items():
        ch_cfg = self.scan_settings.channels[ch_idx]
        eff_um = self.config.calibration.microns_per_pixel_x * ch_cfg.acquisition_resolution_um
        self.db.save_well_image(
          scan_id,
          wname,
          ch_idx,
          ch_cfg.channel_name,
          arr,
          fov_index=-1,
          microns_per_pixel=eff_um,
          z_mm=z_mm,
          exposure_us=ch_cfg.exposure_us,
          gain=ch_cfg.gain,
          compact=compact,
        )
        # Store individual FOV tiles when <= 16 FOVs for single-FOV export
        for f_i, tile in enumerate(tiles_by_ch.get(ch_idx, [])[:16]):
          self.db.save_well_image(
            scan_id,
            wname,
            ch_idx,
            ch_cfg.channel_name,
            tile,
            fov_index=f_i,
            microns_per_pixel=eff_um,
            z_mm=z_mm,
            exposure_us=ch_cfg.exposure_us,
            gain=ch_cfg.gain,
            compact=compact,
          )

    async def _job() -> None:
      try:
        await self.instrument.run_scan(self.scan_settings, on_progress=_on_prog, on_well_complete=_on_well)
      finally:
        self.scan_progress["running"] = False
        self.scan_progress["percent"] = 100
        self.scan_progress["message"] = "Scan complete"

    self.runner.submit(_job())
    return scan_id

  # -- Analysis & Gating -----------------------------------------------------

  def load_existing_scan(self, scan_id: str, result_id: Optional[str] = None) -> Dict[str, Any]:
    scan = self.db.get_scan(scan_id)
    if scan is None:
      raise KeyError(f"Scan {scan_id} not found")
    prof = self.db.get_plate_profile(scan["plate_profile_name"])
    self.active_plate_profile = prof
    self.instrument.set_plate_profile(prof)
    self.active_plate_db_id = scan["plate_db_id"]
    self.active_plate_id = scan["plate_id"]
    self.active_scan_id = scan_id
    self.scan_settings = dataclass_from_dict(ScanAcquisitionSettings, json.loads(scan["acquisition_settings_json"]))
    wells = self.db.list_scan_wells(scan_id)
    if wells:
      self.active_well = wells[0]
    self.analysis_by_well.clear()

    if result_id:
      res = self.db.get_scan_result(result_id)
      if res:
        self.active_result_id = result_id
        self.analysis_settings = dataclass_from_dict(AnalysisSettings, json.loads(res["analysis_settings_json"]))
        self.classification_settings = dataclass_from_dict(ClassificationSettings, json.loads(res["classification_settings_json"]))
    return {"scan_id": scan_id, "result_id": self.active_result_id, "wells": wells}

  def _load_well_channels(self, scan_id: str, well_name: str) -> Tuple[Dict[str, np.ndarray], float]:
    meta = [m for m in self.db.list_well_images_meta(scan_id, well_name) if m["fov_index"] < 0]
    imgs: Dict[str, np.ndarray] = {}
    um_px = 1.05456
    for m in meta:
      arr = self.db.load_well_image(scan_id, well_name, m["channel_index"], fov_index=-1)
      if arr is not None:
        imgs[m["channel_name"]] = arr
        um_px = float(m["microns_per_pixel"])
    return imgs, um_px

  def preview_well_analysis(self, well_name: Optional[str] = None) -> Dict[str, Any]:
    if not self.active_scan_id:
      raise RuntimeError("No active scan loaded")
    w = well_name or self.active_well
    self.active_well = w
    imgs, um_px = self._load_well_channels(self.active_scan_id, w)
    if not imgs:
      return {"well": w, "metrics": {}, "objects": []}
    res = analyze_well(w, imgs, self.analysis_settings, self.active_plate_profile, microns_per_pixel=um_px)
    _, class_sets, class_metrics = evaluate_classification(self.classification_settings, res.objects)
    res.metrics.update(class_metrics)
    self.analysis_by_well[w] = res
    return {
      "well": w,
      "metrics": res.metrics,
      "objects": [{k: v for k, v in o.items() if k != "BBox"} for o in res.objects],
      "class_sets": {k: sorted(v) for k, v in class_sets.items()},
    }

  def start_full_analysis(self, description: str = "") -> str:
    if not self.active_scan_id:
      raise RuntimeError("No active scan to analyze")
    scan_id = self.active_scan_id
    wells = self.db.list_scan_wells(scan_id)
    result_id = self.db.create_scan_result(
      scan_id,
      self.scan_settings.application_suite,
      self.scan_settings.application_name,
      self.analysis_settings,
      self.classification_settings,
      analyzed_by=(self.current_user or {}).get("login_id", "Ladmin"),
      description=description or self.analysis_settings.name,
    )
    self.active_result_id = result_id
    self.analysis_progress = {"running": True, "done": 0, "total": len(wells), "message": "Analyzing...", "percent": 0}

    def _worker() -> None:
      try:
        for idx, wname in enumerate(wells):
          imgs, um_px = self._load_well_channels(scan_id, wname)
          if not imgs:
            continue
          res = analyze_well(wname, imgs, self.analysis_settings, self.active_plate_profile, microns_per_pixel=um_px)
          _, _, class_metrics = evaluate_classification(self.classification_settings, res.objects)
          res.metrics.update(class_metrics)
          self.analysis_by_well[wname] = res
          self.db.save_well_result(
            result_id,
            wname,
            res.metrics,
            res.objects,
            label_mask=res.label_mask,
            well_mask=res.well_mask,
          )
          self.analysis_progress = {
            "running": True,
            "done": idx + 1,
            "total": len(wells),
            "message": f"Analyzed {wname}",
            "percent": int(round((idx + 1) / max(1, len(wells)) * 100)),
          }
      finally:
        self.analysis_progress["running"] = False
        self.analysis_progress["percent"] = 100
        self.analysis_progress["message"] = "Analysis complete"

    threading.Thread(target=_worker, daemon=True).start()
    return result_id

  def render_well_composite(
    self,
    scan_id: str,
    well_name: str,
    channel_prefs: Optional[Dict[str, Any]] = None,
    overlay_prefs: Optional[Dict[str, Any]] = None,
    image_mode: str = "Original Image",
    selected_object_id: Optional[int] = None,
    max_dim: int = 1024,
  ) -> bytes:
    imgs, _ = self._load_well_channels(scan_id, well_name)
    if not imgs:
      return render_composite_png([], max_dim=256)

    prefs = channel_prefs or self.channel_display_prefs
    default_colors = {
      "brightfield": "#FFFFFF",
      "cells": "#FFFFFF",
      "mask": "#FFFFFF",
      "green": "#22C55E",
      "live": "#22C55E",
      "red": "#EF4444",
      "dead": "#EF4444",
      "blue": "#3B82F6",
      "total": "#3B82F6",
      "far red": "#D97706",
    }

    # Check if we have intermediate segmentation / well_result
    well_res = self.analysis_by_well.get(well_name)
    if well_res is None and self.active_result_id:
      loaded = self.db.load_well_result(self.active_result_id, well_name)
      if loaded:
        well_res = WellAnalysisResult(
          well_name=well_name,
          metrics=loaded["metrics"],
          objects=loaded["objects"],
          label_mask=loaded["label_mask"],
          well_mask=loaded["well_mask"],
          intermediates_by_channel={},
        )

    layers: List[Dict[str, Any]] = []
    for ch_name, arr in imgs.items():
      p = prefs.get(ch_name, {})
      low = ch_name.lower()
      is_bf = ("brightfield" in low or "mask" in low or "cells" in low) and "fl" not in low
      col = p.get("color") or next((v for k, v in default_colors.items() if k in low), "#FFFFFF" if is_bf else "#22C55E")
      disp_arr = arr
      if image_mode != "Original Image" and well_res and ch_name in well_res.intermediates_by_channel:
        seg = well_res.intermediates_by_channel[ch_name]
        if image_mode == "Pre-Processed Image":
          disp_arr = seg.preprocessed
        elif image_mode == "Background Image":
          disp_arr = seg.background
        elif image_mode == "Segmented Image":
          disp_arr = (seg.binary_mask.astype(np.uint8) * 255)
        elif image_mode == "Well Mask":
          disp_arr = (seg.well_mask.astype(np.uint8) * 255)
      layers.append(
        {
          "array": disp_arr,
          "is_brightfield": is_bf,
          "visible": p.get("visible", True),
          "color": col,
          "gain": p.get("gain", 1.0),
          "background_sub": p.get("background_sub", 0.0),
        }
      )

    # Color objects by Class in GATE/RESULTS view if assigned
    ov = dict(overlay_prefs or {})
    if well_res and well_res.objects:
      _, class_sets, _ = evaluate_classification(self.classification_settings, well_res.objects)
      obj_colors: Dict[int, Tuple[int, int, int]] = {}
      for cname, indices in class_sets.items():
        if cname == "Total":
          continue
        c_hex = self.classification_settings.class_colors.get(cname, "#16A34A")
        c_rgb = _hex_to_rgb(c_hex)
        for idx in indices:
          oid = well_res.objects[idx]["Object ID"]
          obj_colors[oid] = c_rgb
      if obj_colors:
        ov["object_colors"] = obj_colors

    return render_composite_png(
      layers,
      label_mask=well_res.label_mask if well_res else None,
      well_mask=well_res.well_mask if well_res else None,
      objects=well_res.objects if well_res else None,
      overlays_cfg=ov,
      selected_object_id=selected_object_id,
      max_dim=max_dim,
    )

  # -- Gating Operations -----------------------------------------------------

  def gate_evaluate_well(self, well_name: Optional[str] = None) -> Dict[str, Any]:
    w = well_name or self.active_well
    if w not in self.analysis_by_well:
      self.preview_well_analysis(w)
    res = self.analysis_by_well.get(w)
    if res is None:
      return {"well": w, "plots": [], "populations": {}, "classes": {}, "class_metrics": {}, "objects": []}

    pop_sets, class_sets, class_metrics = evaluate_classification(self.classification_settings, res.objects)
    pop_summaries: Dict[str, Any] = {}
    for pid, pop in self.classification_settings.populations.items():
      members = pop_sets.get(pid, set())
      pop_summaries[pid] = {
        "pop_id": pid,
        "name": pop.name,
        "source_label": pop.source_label,
        "color": pop.color,
        "is_logical": pop.is_logical,
        "logical_expression": pop.logical_expression,
        "assigned_classes": pop.assigned_classes,
        "count": len(members),
        "indices": sorted(members),
        "statistics": population_statistics(res.objects, members),
      }

    class_summaries: Dict[str, Any] = {}
    for cname in list(self.classification_settings.class_colors.keys()):
      members = class_sets.get(cname, set())
      class_summaries[cname] = {
        "name": cname,
        "color": self.classification_settings.class_colors.get(cname, "#1D4ED8"),
        "count": len(members),
        "indices": sorted(members),
        "statistics": population_statistics(res.objects, members),
      }

    return {
      "well": w,
      "populations": pop_summaries,
      "classes": class_summaries,
      "class_metrics": class_metrics,
      "objects": [{k: v for k, v in o.items() if k != "BBox"} for o in res.objects],
      "gates": [asdict(g) for g in self.classification_settings.gates],
      "plots": [asdict(p) for p in self.classification_settings.plots],
    }

  # -- Growth Tracking & Reports ---------------------------------------------

  def build_growth_tracking_report(
    self,
    scan_result_ids: List[str],
    metric_name: str = "Mean Area (um^2)",
    well_name: Optional[str] = None,
  ) -> Dict[str, Any]:
    entries: List[Tuple[str, Dict[str, Dict[str, Any]]]] = []
    for rid in scan_result_ids:
      sr = self.db.get_scan_result(rid)
      if not sr:
        continue
      sc = self.db.get_scan(sr["scan_id"])
      if not sc:
        continue
      wr = self.db.list_well_results(rid)
      entries.append((sc["scan_time"], wr))
    entries.sort(key=lambda item: item[0])
    if not entries:
      return {"error": "No analyzed scans selected"}

    timestamps = [e[0] for e in entries]
    # Per-well series + combined plate mean
    all_wells = sorted({w for _, wr in entries for w in wr.keys()})
    per_well: Dict[str, Any] = {}
    for w in all_wells:
      vals = [float(wr.get(w, {}).get("metrics", {}).get(metric_name, 0.0)) for _, wr in entries]
      fit = fit_growth_curve(timestamps, vals)
      per_well[w] = asdict(fit)

    if well_name and well_name in per_well:
      combined_vals = per_well[well_name]["values"]
    else:
      combined_vals = [
        float(np.mean([float(wr[w]["metrics"].get(metric_name, 0.0)) for w in wr.keys()]))
        if wr
        else 0.0
        for _, wr in entries
      ]
    combined_fit = fit_growth_curve(timestamps, combined_vals)
    return {
      "metric": metric_name,
      "timestamps": timestamps,
      "combined": asdict(combined_fit),
      "per_well": per_well,
    }

  # -- Exports & Demo Longitudinal Dataset -----------------------------------

  def seed_organoid_demo_timecourse(self) -> Dict[str, Any]:
    """Generate a realistic 4-day longitudinal 96-well organoid drug-response scan & analysis."""
    prof = self.db.get_plate_profile("96-Well Nexcelom3D ULA-96U Plate")
    self.instrument.set_plate_profile(prof)
    plate_id = f"Organoid_Drug_Screen_{datetime.now().strftime('%m%d_%H%M')}"
    pdb_id = self.db.get_or_create_plate(
      plate_id,
      prof.name,
      folder="Demo",
      description="3D Organoids treated across Columns 1-12 (Vehicle -> 10 uM compound), Days 0, 2, 4, 7",
      created_by="Demo",
    )
    self.active_plate_db_id = pdb_id
    self.active_plate_id = plate_id
    self.active_plate_profile = prof

    wells = [prof.well_name(r, c) for r in range(1, 3) for c in range(1, 11)]  # B2..C11 (10-pt dose response in duplicate)
    self.scan_settings = ScanAcquisitionSettings(
      application_suite="Organoid AI",
      application_name="Organoid Brightfield + FL",
      channels=[
        ChannelAcquisitionConfig("Brightfield", "Custom Channel", "Brightfield", 2, 1200, 1.0),
        ChannelAcquisitionConfig("Calcein Green", "Custom Channel", "Green 483/536", 2, 45000, 1.2),
        ChannelAcquisitionConfig("PI Red", "Custom Channel", "Red 531/629", 2, 45000, 1.2),
      ],
      selected_wells=wells,
    )
    self.analysis_settings = AnalysisSettings(
      name="Organoid Multi-Zone + Viability",
      well_mask_enabled=True,
      well_mask_mode="Automatic",
      well_mask_percent=95.0,
      identification_by_channel={
        "Brightfield": IdentificationSettings("Brightfield", "Organoid Multi-Zone", 18, "High", 24, 0.0, True, True),
        "Calcein Green": IdentificationSettings("Calcein Green", "Fluorescence", 22, "High", 18, 0.0, True, False),
        "PI Red": IdentificationSettings("PI Red", "Fluorescence", 22, "High", 18, 0.0, True, False),
      },
      prefiltering_by_feature={
        "Brightfield": PreFilteringSettings("Brightfield", min_area_um2=1500.0, max_area_um2=1500000.0),
      },
    )

    t_base = datetime.now() - timedelta(days=7)
    created_scans: List[str] = []
    created_results: List[str] = []
    assert self.instrument.world is not None

    for day in (0.0, 2.0, 4.0, 7.0):
      self.instrument.world.set_plate_profile(prof, time_day=day)
      ts = (t_base + timedelta(days=day)).isoformat(timespec="seconds")
      sid = self.db.create_scan(
        pdb_id,
        self.scan_settings,
        scanned_by="Demo",
        description=f"Day {int(day)}",
        scan_time=ts,
      )
      rid = self.db.create_scan_result(
        sid,
        self.scan_settings.application_suite,
        self.scan_settings.application_name,
        self.analysis_settings,
        self.classification_settings,
        analyzed_by="Demo",
        description=f"Organoid Day {int(day)} Analysis",
      )
      for w in wells:
        r, c = prof.parse_well_name(w)
        wx, wy = prof.well_center_sample_mm(r, c)
        self.instrument.world.motor_ticks[1] = self.instrument.x_axis.mm_to_encoder_ticks(
          self.instrument.coordinate_systems().sample_mm_to_stage_mm(wx, wy)[0]
        )
        self.instrument.world.motor_ticks[2] = self.instrument.y_axis.mm_to_encoder_ticks(
          self.instrument.coordinate_systems().sample_mm_to_stage_mm(wx, wy)[1]
        )
        imgs_by_name: Dict[str, np.ndarray] = {}
        for ch_idx, ch_cfg in enumerate(self.scan_settings.channels):
          ch_key = channel_name_to_config_key(ch_cfg.illumination)
          ch_meta = self.config.channels[ch_key]
          self.instrument.world.motor_ticks[3] = self.instrument.z_axis.mm_to_encoder_ticks(
            self.config.calibration.calibrated_z_position + ch_meta.z_offset_to_brightfield_mm - (0.025 if ch_key == "brightfield" else 0.0)
          )
          self.instrument.world.galvo_dac[0] = 32767 - int(5.0 * 3276.75)
          self.instrument.world.galvo_dac[1] = 32767 + int(5.0 * 3276.75)
          if ch_key == "brightfield":
            self.instrument.world.analog_out[0] = 3200
            self.instrument.world.analog_out[2] = 0
            self.instrument.world.digital_out_mask = 0
          else:
            self.instrument.world.analog_out[0] = 0
            self.instrument.world.analog_out[2] = 3200
            bval = ch_meta.bit_value or 1
            b0 = 1 if (bval & 2) else 0
            b1 = 1 if (bval & 1) else 0
            self.instrument.world.digital_out_mask = (1 << 2) | (b0 << 0) | (b1 << 1)
          arr = self.instrument.world.render_frame(384, 384, 8, ch_cfg.exposure_us / 1000.0, ch_cfg.gain, binning=5)
          imgs_by_name[ch_cfg.channel_name] = arr
          self.db.save_well_image(
            sid, w, ch_idx, ch_cfg.channel_name, arr, fov_index=-1, microns_per_pixel=10.55, compact=True
          )

        res = analyze_well(w, imgs_by_name, self.analysis_settings, prof, microns_per_pixel=10.55)
        self.db.save_well_result(rid, w, res.metrics, res.objects, label_mask=res.label_mask, well_mask=res.well_mask)
        if day == 7.0:
          self.analysis_by_well[w] = res

      created_scans.append(sid)
      created_results.append(rid)

    self.active_scan_id = created_scans[-1]
    self.active_result_id = created_results[-1]
    self.active_well = wells[0]
    self.instrument.world.set_plate_profile(prof, time_day=7.0)
    return {"plate_id": plate_id, "scan_ids": created_scans, "result_ids": created_results, "wells": wells}

  def export_results_bundle(
    self,
    result_id: str,
    export_well: bool = True,
    well_format: str = "Tabular (*.csv)",
    export_object: bool = False,
    object_format: str = "CSV",
    export_images: bool = False,
    image_format: str = "TIFF",
  ) -> List[str]:
    sr = self.db.get_scan_result(result_id)
    if not sr:
      raise KeyError("Scan result not found")
    sc = self.db.get_scan(sr["scan_id"])
    prof = self.db.get_plate_profile(sc["plate_profile_name"])
    wr = self.db.list_well_results(result_id)
    well_metrics = {w: v["metrics"] for w, v in wr.items()}
    well_objects = {w: v["objects"] for w, v in wr.items()}
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = self.db.exports_dir / f"{sc['plate_id']}_{stamp}"
    files: List[str] = []

    if export_well:
      p = export_well_level_csv(well_metrics, prof, base.with_name(f"{base.name}_well_level.csv"), layout=well_format)
      files.append(str(p))
      self.db.mark_result_reported(result_id)

    if export_object:
      fmt = object_format.upper()
      if fmt == "CSV":
        files.append(str(export_object_level_csv(well_objects, prof, base.with_name(f"{base.name}_objects.csv"))))
      elif "FCS" in fmt:
        if "MULTIPLE" in fmt:
          for w, objs in well_objects.items():
            files.append(str(export_object_level_fcs({w: objs}, prof, base.with_name(f"{base.name}_{w}.fcs"), plate_id=sc["plate_id"])))
        else:
          files.append(str(export_object_level_fcs(well_objects, prof, base.with_name(f"{base.name}_objects.fcs"), plate_id=sc["plate_id"])))
      elif "ICE" in fmt or "ACS" in fmt:
        wimgs = {w: self._load_well_channels(sc["id"], w)[0] for w in wr.keys()}
        files.append(
          str(
            export_ice_or_acs(
              well_objects,
              wimgs,
              prof,
              base.with_name(f"{base.name}.{'acs' if 'ACS' in fmt else 'ice'}"),
              include_images=("WITHOUT" not in fmt),
              compress_acs=("ACS" in fmt),
              plate_id=sc["plate_id"],
            )
          )
        )

    if export_images:
      img_dir = self.db.exports_dir / f"{base.name}_images"
      img_dir.mkdir(parents=True, exist_ok=True)
      for w in wr.keys():
        imgs, _ = self._load_well_channels(sc["id"], w)
        for ch_name, arr in imgs.items():
          p = export_image_array(arr, img_dir / f"{w}_{ch_name.replace(' ', '_')}", image_format=image_format)
          files.append(str(p))
    return files

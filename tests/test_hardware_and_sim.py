"""Tests for Celigo hardware protocol, Smooth/Fast motors, Galvo polynomial calibration, AF, and simulator."""

import asyncio
import math
import numpy as np

from openceligo.core.plate_profiles import PLATE_PROFILE_BY_NAME
from openceligo.hardware.calibration import (
  calibrate_flat_field,
  calibrate_galvo_polynomial,
  calibrate_plate_alignment,
  calibrate_plate_focus_map,
  discover_attached_hardware,
  phase_correlation_shift,
)
from openceligo.hardware.config import CeligoConfig
from openceligo.hardware.galvo import evaluate_polynomial, fit_2d_cubic_polynomial
from openceligo.hardware.instrument import CeligoInstrument
from openceligo.hardware.navigation import plan_well_fovs


def test_discovery_and_config_roundtrip(tmp_path):
  rep = discover_attached_hardware()
  assert len(rep.cameras) >= 3  # lumenera, avt_pike, simulated
  cfg = CeligoConfig.factory_default()
  out = cfg.save_json(tmp_path / "cfg.json")
  loaded = CeligoConfig.load_json(out)
  assert loaded.calibration.image_width_pixels == 2048
  assert loaded.channels["brightfield"].logical_filter == 1


def test_galvo_cubic_polynomial_solver():
  # Synthetic non-linear barrel distortion field
  pts_v = []
  pts_mm = []
  for vx in np.linspace(-2.0, 2.0, 5):
    for vy in np.linspace(-2.0, 2.0, 5):
      mx = 1.31 * vx - 0.004 * vy + 0.0012 * (vx ** 2) - 0.0005 * (vx * vy)
      my = 1.32 * vy + 0.005 * vx - 0.0010 * (vy ** 2) + 0.0003 * (vy ** 3)
      pts_v.append((float(vx), float(vy)))
      pts_mm.append((float(mx), float(my)))
  poly = fit_2d_cubic_polynomial(pts_v, pts_mm)
  ox, oy = evaluate_polynomial(poly.forward, 1.5, -1.0)
  rx, ry = evaluate_polynomial(poly.reverse, ox, oy)
  assert math.isclose(rx, 1.5, abs_tol=1e-2)
  assert math.isclose(ry, -1.0, abs_tol=1e-2)


def test_phase_correlation_shift():
  rng = np.random.default_rng(1)
  img = rng.normal(128, 25, (128, 128)).astype(np.float32)
  from scipy import ndimage
  img = ndimage.gaussian_filter(img, 2.0)
  shifted = ndimage.shift(img, shift=(6.4, -4.2), mode="wrap")
  dx, dy = phase_correlation_shift(img, shifted)
  assert math.isclose(dx, -4.2, abs_tol=0.35)
  assert math.isclose(dy, 6.4, abs_tol=0.35)


def test_navigation_sampling_and_off_axis():
  cfg = CeligoConfig.factory_default()
  inst = CeligoInstrument(config=cfg, use_simulator=True)
  coords = inst.coordinate_systems()

  p96 = PLATE_PROFILE_BY_NAME["96-Well Nexcelom3D ULA-96U Plate"]
  fovs_full = plan_well_fovs(p96, ["B2"], coords, cfg.calibration, cfg.navigation, sampling_fovs=None)
  assert len(fovs_full) == 16  # 4x4 FOVs per 96-well
  fovs_4 = plan_well_fovs(p96, ["B2"], coords, cfg.calibration, cfg.navigation, sampling_fovs=4)
  assert len(fovs_4) == 4

  p384 = PLATE_PROFILE_BY_NAME["384-Well Greiner 781091 Plate"]
  fovs_off = plan_well_fovs(p384, ["A1", "A2", "B1", "B2"], coords, cfg.calibration, cfg.navigation, off_axis=True)
  assert len(fovs_off) == 4
  assert len({f.block_index for f in fovs_off}) == 1  # All 4 wells captured in a single FOR stage move!


def test_instrument_lifecycle_autofocus_and_calibration():
  async def _run():
    inst = CeligoInstrument(use_simulator=True)
    await inst.setup()
    assert inst.is_connected
    assert inst.x_axis.has_position_reference
    assert inst.y_axis.has_position_reference
    assert inst.z_axis.has_position_reference

    # Smooth S-curve mode & drawer eject/load
    inst.set_stage_motion_mode("Smooth")
    assert inst.x_axis._active_s_curve() == inst.x_axis.config.moderate_s_acceleration
    await inst.open_drawer()
    await inst.close_drawer("B2")

    # Hardware Auto Focus & Image Auto Focus (Bright Focus vs Best Contrast)
    z_hwaf = await inst.hardware_auto_focus()
    assert 2.0 < z_hwaf < 3.5

    z_bf, score_bf, samples = await inst.autofocus_image(channel="brightfield", focus_mode="Fine", target_plane="Bright Focus")
    assert len(samples) >= 5
    assert score_bf > 0

    # 2 um/px resolution binning + Auto Exposure/Gain
    await inst.set_acquisition_resolution(2)
    assert inst.camera.width == 1024 and inst.camera.height == 1024
    await inst.select_channel("brightfield")
    await inst.set_illumination_enabled(True)
    exp_us, gain = await inst.auto_calc_exposure_gain("brightfield")
    assert exp_us > 0 and gain >= 1.0
    await inst.turn_off_illumination()

    # Calibration routines (Plate alignment, Flat-field, Galvo poly, Focus map)
    off, theta = await calibrate_plate_alignment(inst, inst.plate_profile, mode="Single Well", well_name="A1")
    assert abs(off[0]) < 1.0 and abs(off[1]) < 1.0

    dark, gain_map = await calibrate_flat_field(inst, channel="brightfield", num_frames=2)
    assert gain_map.shape == (1024, 1024)
    assert 0.5 <= float(gain_map.min()) <= float(gain_map.max()) <= 2.0

    fmap = await calibrate_plate_focus_map(inst, inst.plate_profile, wells=["A1", "A12", "H12"])
    assert len(fmap.points_xy_z_mm) == 3

    await inst.stop()

  asyncio.run(_run())

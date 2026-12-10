"""Tests for FOV stitching, well masking, organoid segmentation, and Table 4 feature extraction."""

import numpy as np

from openceligo.analysis.features import analyze_well
from openceligo.analysis.focus import compute_focus_score
from openceligo.analysis.stitching import stitch_well_fovs
from openceligo.analysis.well_mask import build_well_mask
from openceligo.core.models import AnalysisSettings, IdentificationSettings, PreFilteringSettings
from openceligo.core.plate_profiles import PLATE_PROFILE_BY_NAME
from openceligo.hardware.config import CeligoConfig
from openceligo.hardware.simulator import VirtualCeligoWorld


def test_fov_feather_stitching():
  t1 = np.full((100, 100), 120, dtype=np.uint8)
  t2 = np.full((100, 100), 140, dtype=np.uint8)
  stitched = stitch_well_fovs([t1, t2], [(0.0, 0.0), (80.0, 0.0)])
  assert stitched.shape == (100, 180)
  assert 120 <= stitched[50, 90] <= 140


def test_well_mask_and_organoid_segmentation():
  cfg = CeligoConfig.factory_default()
  world = VirtualCeligoWorld(cfg, seed=77)
  prof = PLATE_PROFILE_BY_NAME["96-Well Nexcelom3D ULA-96U Plate"]
  world.set_plate_profile(prof, time_day=4.0)

  # Position stage on B2
  wx, wy = prof.well_center_sample_mm(1, 1)
  from openceligo.hardware.coordinates import CoordinateSystems
  coords = CoordinateSystems.from_config(cfg.calibration, cfg.hardware_defaults)
  sx, sy = coords.sample_mm_to_stage_mm(wx, wy)

  from openceligo.hardware.motors import LinearAxis, MotorController
  world.motor_ticks[1] = round((sx + cfg.hardware.x_axis.home_offset) / cfg.hardware.x_axis.mm_per_encoder_tick)
  world.motor_ticks[2] = round((-sy + cfg.hardware.y_axis.home_offset) / cfg.hardware.y_axis.mm_per_encoder_tick)
  world.motor_ticks[3] = round((cfg.calibration.calibrated_z_position - 0.02 + cfg.hardware.z_axis.home_offset) / cfg.hardware.z_axis.mm_per_encoder_tick)
  world.galvo_dac[0] = round(-5.0 * 3276.75 + 32767.5)
  world.galvo_dac[1] = round(5.0 * 3276.75 + 32767.5)
  world.analog_out[0] = 3200
  world.analog_out[2] = 0
  world.digital_out_mask = 0

  bf = world.render_frame(512, 512, 8, 1.2, 1.0, binning=4)

  # Render Green & Red fluorescence
  world.analog_out[0] = 0
  world.analog_out[2] = 3200
  world.digital_out_mask = (1 << 2) | (1 << 1)  # bit_value 1 = Green
  gr = world.render_frame(512, 512, 8, 45.0, 1.2, binning=4)

  for algo in ("Organoid Multi-Zone", "Dark Object", "Texture"):
    aset = AnalysisSettings(
      well_mask_enabled=True,
      well_mask_mode="Automatic",
      well_mask_percent=95.0,
      compute_concentration=True,
      sample_volume_ul=100.0,
      identification_by_channel={
        "Brightfield": IdentificationSettings("Brightfield", algo, 15, "High", 18, 0.0, True, True),
        "Green": IdentificationSettings("Green", "Fluorescence", 20, "High", 16, 0.0, True, False),
      },
      prefiltering_by_feature={
        "Brightfield": PreFilteringSettings("Brightfield", min_area_um2=1000.0, max_area_um2=2000000.0),
      },
    )
    res = analyze_well("B2", {"Brightfield": bf, "Green": gr}, aset, prof, microns_per_pixel=8.44)
    assert res.metrics["Total Count"] >= 1, f"{algo} failed to detect organoid"
    obj = res.objects[0]
    assert 0.0 < obj["Form Factor"] <= 1.0
    assert 0.0 < obj["Smoothness"] <= 1.0
    assert 0.0 < obj["Aspect Ratio"] <= 1.0
    assert obj["Diameter (um)"] > 50.0
    assert res.metrics["Confluence (%)"] > 0.0
    assert isinstance(res.metrics["Concentration (cells/mL)"], float)


def test_focus_metrics_distinguish_sharp_vs_blurred():
  from scipy import ndimage
  base = np.full((128, 128), 140.0, dtype=np.float32)
  yy, xx = np.ogrid[:128, :128]
  r = np.hypot(xx - 64, yy - 64)
  base[(r > 12) & (r < 17)] -= 50.0
  base[r <= 12] += 35.0
  blurred = ndimage.gaussian_filter(base, sigma=4.0)
  assert compute_focus_score(base, "Bright Focus") > compute_focus_score(blurred, "Bright Focus")
  assert compute_focus_score(base, "Best Contrast") > compute_focus_score(blurred, "Best Contrast")

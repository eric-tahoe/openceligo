"""Well, Sampling, Multi-FOR, and Off-Axis FOV navigation planning."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from openceligo.core.plate_profiles import PlateProfile
from openceligo.hardware.config import CalibrationConfig, NavigationConfig
from openceligo.hardware.coordinates import Coordinate2D, CoordinateSystems


@dataclass(frozen=True)
class PlannedFOV:
  fov_index: int
  grid_row: int
  grid_col: int
  sample_x_mm: float
  sample_y_mm: float
  stage_x_mm: float
  stage_y_mm: float
  galvo_offset_x_mm: float
  galvo_offset_y_mm: float
  well_name: str
  block_index: int


def effective_fov_mm(calibration: CalibrationConfig, navigation: NavigationConfig) -> Coordinate2D:
  frame_x = calibration.image_width_pixels * calibration.microns_per_pixel_x / 1000.0
  frame_y = calibration.image_height_pixels * calibration.microns_per_pixel_y / 1000.0
  return (
    max(0.1, frame_x - 2.0 * navigation.frame_overlap_x_mm),
    max(0.1, frame_y - 2.0 * navigation.frame_overlap_y_mm),
  )


def well_fov_grid_shape(
  profile: PlateProfile,
  sampling_fovs: Optional[int] = None,
) -> Tuple[int, int]:
  """Determine (cols, rows) FOV grid for a well, supporting Sampling (Section 6.7.5.1)."""
  max_c, max_r = profile.default_fov_grid
  if sampling_fovs is None or sampling_fovs >= max_c * max_r:
    return max_c, max_r
  if sampling_fovs <= 1:
    return 1, 1
  side = math.isqrt(sampling_fovs)
  if side * side == sampling_fovs:
    return min(side, max_c), min(side, max_r)
  # Non-square numerical entry (Section 6.7.5.1)
  cols = min(max_c, max(1, math.ceil(math.sqrt(sampling_fovs))))
  rows = min(max_r, max(1, math.ceil(sampling_fovs / cols)))
  return cols, rows


def plan_well_fovs(
  profile: PlateProfile,
  well_names: Sequence[str],
  coordinates: CoordinateSystems,
  calibration: CalibrationConfig,
  navigation: NavigationConfig,
  sampling_fovs: Optional[int] = None,
  selected_fov_indices: Optional[Sequence[int]] = None,
  off_axis: bool = False,
) -> List[PlannedFOV]:
  """Compile stage FOR blocks and serpentine galvo FOV offsets for selected wells.

  Supports:
  - Single-FOR wells (96-well 4x4=16 FOVs)
  - Multi-FOR large wells (6-well, 12-well, 24-well, dishes, flasks)
  - Sampling (1x1, 2x2, 3x3, or custom N FOVs centered in the well)
  - Off-Axis grouping (4 wells per FOR for 384-well, 16 wells per FOR for 1536-well)
  """
  eff_x, eff_y = effective_fov_mm(calibration, navigation)
  max_galvo_c = max(1, math.floor(2.0 * navigation.max_galvo_deflection_x_mm / eff_x))
  max_galvo_r = max(1, math.floor(2.0 * navigation.max_galvo_deflection_y_mm / eff_y))

  planned: List[PlannedFOV] = []
  block_idx = 0

  # Off-Axis grouping for 384-well (2x2 wells/FOR) & 1536-well (4x4 wells/FOR)
  if off_axis and profile.supports_off_axis and profile.wells in (384, 1536):
    group_side = 2 if profile.wells == 384 else 4
    selected_set = {w.strip().upper() for w in well_names}
    groups: Dict[Tuple[int, int], List[Tuple[int, int, str]]] = {}
    for w in well_names:
      r, c = profile.parse_well_name(w)
      g_key = (r // group_side, c // group_side)
      groups.setdefault(g_key, []).append((r, c, w.strip().upper()))

    for g_key in sorted(groups.keys()):
      members = groups[g_key]
      xs = [profile.well_center_sample_mm(r, c)[0] for r, c, _ in members]
      ys = [profile.well_center_sample_mm(r, c)[1] for r, c, _ in members]
      for_cx = (min(xs) + max(xs)) / 2.0
      for_cy = (min(ys) + max(ys)) / 2.0
      sx, sy = coordinates.sample_mm_to_stage_mm(for_cx, for_cy)
      for r, c, wname in members:
        wx, wy = profile.well_center_sample_mm(r, c)
        planned.append(
          PlannedFOV(
            fov_index=0,
            grid_row=0,
            grid_col=0,
            sample_x_mm=wx,
            sample_y_mm=wy,
            stage_x_mm=sx,
            stage_y_mm=sy,
            galvo_offset_x_mm=wx - for_cx,
            galvo_offset_y_mm=wy - for_cy,
            well_name=wname,
            block_index=block_idx,
          )
        )
      block_idx += 1
    return planned

  # Standard On-Axis well-by-well planning (with multi-FOR chunking for large wells)
  cols, rows = well_fov_grid_shape(profile, sampling_fovs)
  for w in well_names:
    r, c = profile.parse_well_name(w)
    wname = profile.well_name(r, c)
    w_cx, w_cy = profile.well_center_sample_mm(r, c)

    first_c = -(cols - 1) / 2.0
    first_r = -(rows - 1) / 2.0
    x_positions = [w_cx + (first_c + ci) * eff_x for ci in range(cols)]
    y_positions = [w_cy + (first_r + ri) * eff_y for ri in range(rows)]

    # Group FOV grid into chunks within galvo deflection reach
    c_chunks = [list(range(i, min(cols, i + max_galvo_c))) for i in range(0, cols, max_galvo_c)]
    r_chunks = [list(range(i, min(rows, i + max_galvo_r))) for i in range(0, rows, max_galvo_r)]

    for r_chunk in r_chunks:
      for c_chunk in c_chunks:
        chunk_xs = [x_positions[ci] for ci in c_chunk]
        chunk_ys = [y_positions[ri] for ri in r_chunk]
        for_cx = (min(chunk_xs) + max(chunk_xs)) / 2.0
        for_cy = (min(chunk_ys) + max(chunk_ys)) / 2.0
        sx, sy = coordinates.sample_mm_to_stage_mm(for_cx, for_cy)
        for ri in r_chunk:
          c_iter = c_chunk if ri % 2 == 0 else list(reversed(c_chunk))
          for ci in c_iter:
            fov_idx = ri * cols + ci
            if sampling_fovs is not None and fov_idx >= sampling_fovs:
              continue
            if selected_fov_indices is not None and fov_idx not in selected_fov_indices:
              continue
            fx, fy = x_positions[ci], y_positions[ri]
            planned.append(
              PlannedFOV(
                fov_index=fov_idx,
                grid_row=ri,
                grid_col=ci,
                sample_x_mm=fx,
                sample_y_mm=fy,
                stage_x_mm=sx,
                stage_y_mm=sy,
                galvo_offset_x_mm=fx - for_cx,
                galvo_offset_y_mm=fy - for_cy,
                well_name=wname,
                block_index=block_idx,
              )
            )
        block_idx += 1
  return planned

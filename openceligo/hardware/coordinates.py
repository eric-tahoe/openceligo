"""Affine coordinate transforms (pixel <-> sample-mm <-> stage-mm <-> galvo offset)."""

from __future__ import annotations

import math
from typing import Optional, Tuple

from openceligo.hardware.config import CalibrationConfig, HardwareDefaultConfig

Coordinate2D = Tuple[float, float]
Matrix2x2 = Tuple[float, float, float, float]


def sample_offset_mm_to_galvo_offset_mm(x: float, y: float) -> Coordinate2D:
  if not math.isfinite(x) or not math.isfinite(y):
    raise ValueError("sample offset coordinates must be finite")
  return (-x, y)


def _add(a: Coordinate2D, b: Coordinate2D) -> Coordinate2D:
  return (a[0] + b[0], a[1] + b[1])


def _sub(a: Coordinate2D, b: Coordinate2D) -> Coordinate2D:
  return (a[0] - b[0], a[1] - b[1])


def _mul(a: Coordinate2D, b: Coordinate2D) -> Coordinate2D:
  return (a[0] * b[0], a[1] * b[1])


def _div(a: Coordinate2D, b: Coordinate2D) -> Coordinate2D:
  return (a[0] / b[0], a[1] / b[1])


def _tx(m: Matrix2x2, v: Coordinate2D) -> Coordinate2D:
  return (m[0] * v[0] + m[1] * v[1], m[2] * v[0] + m[3] * v[1])


def _mmul(a: Matrix2x2, b: Matrix2x2) -> Matrix2x2:
  return (
    a[0] * b[0] + a[1] * b[2],
    a[0] * b[1] + a[1] * b[3],
    a[2] * b[0] + a[3] * b[2],
    a[2] * b[1] + a[3] * b[3],
  )


class _CoordinateFrame:
  def __init__(self, reference_point: Coordinate2D, rotation_radians: float, parent: Optional["_CoordinateFrame"]):
    self.parent = parent
    unscaled_ref = parent.to_unscaled_coordinates(reference_point) if parent is not None else reference_point
    self.reference_point = unscaled_ref
    if rotation_radians == 0.0:
      self._rot_from_parent: Matrix2x2 = (1.0, 0.0, 0.0, 1.0)
      self._rot_to_parent: Matrix2x2 = (1.0, 0.0, 0.0, 1.0)
    else:
      c, s = math.cos(rotation_radians), math.sin(rotation_radians)
      self._rot_from_parent = (c, s, -s, c)
      self._rot_to_parent = (c, -s, s, c)
    if parent is None:
      self._cum_offset = unscaled_ref
      self._cum_rot = self._rot_to_parent
    else:
      self._cum_offset = _add(parent._cum_offset, _tx(parent._cum_rot, unscaled_ref))
      self._cum_rot = _mmul(self._rot_to_parent, parent._cum_rot)

  def to_unscaled_coordinates(self, c: Coordinate2D) -> Coordinate2D:
    return c

  def from_unscaled_coordinates(self, c: Coordinate2D) -> Coordinate2D:
    return c

  def to_parent_coordinates(self, local: Coordinate2D) -> Coordinate2D:
    u = self.to_unscaled_coordinates(local)
    p = _add(_tx(self._rot_to_parent, u), self.reference_point)
    return self.parent.from_unscaled_coordinates(p) if self.parent is not None else p

  def from_parent_coordinates(self, parent_coord: Coordinate2D) -> Coordinate2D:
    u = self.parent.to_unscaled_coordinates(parent_coord) if self.parent is not None else parent_coord
    local = _tx(self._rot_from_parent, _sub(u, self.reference_point))
    return self.from_unscaled_coordinates(local)

  def to_root_coordinates(self, local: Coordinate2D) -> Coordinate2D:
    return _add(_tx(self._cum_rot, self.to_unscaled_coordinates(local)), self._cum_offset)


class _ScaledCoordinateFrame(_CoordinateFrame):
  def __init__(self, units: Coordinate2D, offset: Coordinate2D, reference_point: Coordinate2D, rotation_radians: float, parent: Optional[_CoordinateFrame]):
    self._units = units
    self._offset = offset
    super().__init__(reference_point, rotation_radians, parent)

  def from_unscaled_coordinates(self, c: Coordinate2D) -> Coordinate2D:
    return _add(_mul(c, self._units), self._offset)

  def to_unscaled_coordinates(self, c: Coordinate2D) -> Coordinate2D:
    return _div(_sub(c, self._offset), self._units)


class _ScaledShearCoordinateFrame(_CoordinateFrame):
  def __init__(self, units: Coordinate2D, offset: Coordinate2D, shear: float, reference_point: Coordinate2D, rotation_radians: float, parent: Optional[_CoordinateFrame]):
    self._units = units
    self._offset = offset
    self._shear = shear
    super().__init__(reference_point, rotation_radians, parent)

  def from_unscaled_coordinates(self, c: Coordinate2D) -> Coordinate2D:
    scaled = _add(_mul(c, self._units), self._offset)
    return _add(scaled, (scaled[1] * self._shear, 0.0))

  def to_unscaled_coordinates(self, c: Coordinate2D) -> Coordinate2D:
    return _div(_sub(_sub(c, (c[1] * self._shear, 0.0)), self._offset), self._units)


class CoordinateSystems:
  def __init__(self, sample_to_stage: _CoordinateFrame, image_to_stage: _CoordinateFrame):
    self._sample_to_stage = sample_to_stage
    self._image_to_stage = image_to_stage

  @classmethod
  def from_config(
    cls,
    calibration: CalibrationConfig,
    hardware_defaults: HardwareDefaultConfig,
    reference_point_mm: Coordinate2D = (0.0, 0.0),
    binning_divisor: float = 1.0,
    plate_alignment_offset_mm: Coordinate2D = (0.0, 0.0),
    plate_alignment_theta_rad: float = 0.0,
  ) -> "CoordinateSystems":
    plate_corner = (
      calibration.calibrated_plate_corner_x
      + hardware_defaults.default_plate_x_corner_stage_coordinate
      + plate_alignment_offset_mm[0],
      calibration.calibrated_plate_corner_y
      + hardware_defaults.default_plate_y_corner_stage_coordinate
      + plate_alignment_offset_mm[1],
    )
    sample_to_stage = _ScaledShearCoordinateFrame(
      units=(calibration.stage_x_scale, calibration.stage_y_scale),
      offset=(calibration.stage_x_shear_offset, calibration.stage_y_shear_offset),
      shear=calibration.stage_shear,
      reference_point=plate_corner,
      rotation_radians=calibration.calibrated_plate_to_stage_theta_radians + plate_alignment_theta_rad,
      parent=None,
    )
    pixels_per_mm = (
      1000.0 / calibration.microns_per_pixel_x / binning_divisor,
      1000.0 / calibration.microns_per_pixel_y / binning_divisor,
    )
    center_pixel = (
      calibration.image_width_pixels / (2.0 * binning_divisor),
      calibration.image_height_pixels / (2.0 * binning_divisor),
    )
    image_to_stage = _ScaledCoordinateFrame(
      units=pixels_per_mm,
      offset=center_pixel,
      reference_point=reference_point_mm,
      rotation_radians=calibration.image_to_stage_theta_radians,
      parent=sample_to_stage,
    )
    return cls(sample_to_stage, image_to_stage)

  def sample_mm_to_stage_mm(self, x: float, y: float) -> Coordinate2D:
    return self._sample_to_stage.to_parent_coordinates((x, y))

  def stage_mm_to_sample_mm(self, x: float, y: float) -> Coordinate2D:
    return self._sample_to_stage.from_parent_coordinates((x, y))

  def image_pixel_to_sample_mm(self, px: float, py: float) -> Coordinate2D:
    return self._image_to_stage.to_parent_coordinates((px, py))

  def image_pixel_to_stage_mm(self, px: float, py: float) -> Coordinate2D:
    return self._image_to_stage.to_root_coordinates((px, py))

  def sample_mm_to_image_pixel(self, x: float, y: float) -> Coordinate2D:
    return self._image_to_stage.from_parent_coordinates((x, y))

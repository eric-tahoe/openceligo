"""Complete Celigo instrument configuration: vendor XML loader, JSON persistence, and factory defaults.

Solves PyLabRobot's #1 hurdle for eBay Celigo buyers without the vendor PC:
provides validated baseline defaults + JSON calibration persistence + full compatibility
with vendor ConfigFiles XMLs (`USBIOHardwareConfig.config`, `CalibrationConfig.xml`,
`leaphardwarecalibration.config`, etc.).
"""

from __future__ import annotations

import json
import math
import os
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_HARDWARE_CONFIG_FILENAME = "USBIOHardwareConfig.config"
_CONFIG_SUBDIRECTORIES = (
  "",
  "ConfigFiles",
  os.path.join("Celigo", "ConfigFiles"),
  os.path.join("Nexcelom Bioscience", "Celigo", "ConfigFiles"),
  os.path.join("Nexcelom", "Celigo", "ConfigFiles"),
  os.path.join("Cyntellect", "Celigo", "ConfigFiles"),
)


def _xml_local_name(tag: str) -> str:
  return tag.rsplit("}", 1)[-1]


def _leaf_scalars(element: ET.Element) -> Dict[str, str]:
  out: Dict[str, str] = {}
  for child in element:
    if len(child) == 0 and child.text is not None and child.text.strip():
      out[_xml_local_name(child.tag)] = child.text.strip()
  return out


def _all_leaf_scalars(root: ET.Element) -> Dict[str, str]:
  out: Dict[str, str] = {}
  for el in root.iter():
    if len(el) == 0 and el.text is not None and el.text.strip():
      out[_xml_local_name(el.tag)] = el.text.strip()
  return out


class _XmlScalars:
  def __init__(self, scalars: Dict[str, str]) -> None:
    self._scalars = scalars
    self._recognized: set[str] = set()

  def text(self, *tags: str) -> str:
    self._recognized.update(tags)
    for tag in tags:
      val = self._scalars.get(tag)
      if val is not None and val.strip():
        return val.strip()
    raise ValueError(f"Configuration missing field {tags[0]}")

  def integer(self, *tags: str) -> int:
    val = float(self.text(*tags))
    if not math.isfinite(val) or not val.is_integer():
      raise ValueError(f"Field {tags[0]} must be an integer")
    return int(val)

  def integer_or(self, tag: str, fallback: int) -> int:
    self._recognized.add(tag)
    val = self._scalars.get(tag)
    if val is None:
      return fallback
    return int(float(val))

  def floating(self, *tags: str) -> float:
    return float(self.text(*tags))

  def boolean(self, *tags: str) -> bool:
    val = self.text(*tags).lower()
    if val not in ("true", "false"):
      raise ValueError(f"Invalid boolean {val!r}")
    return val == "true"

  def unrecognized(self) -> Dict[str, str]:
    return {k: v for k, v in self._scalars.items() if k not in self._recognized}


@dataclass
class AxisConfig:
  motion_name: str
  config_version: int
  motor_type: int
  comm_index: int
  controller_index: int
  axis_index: int
  enabled: bool
  max_velocity: float
  max_acceleration: float
  max_deceleration: float
  max_s_acceleration: int
  moderate_acceleration: float
  minimum_acceleration: float
  moderate_s_acceleration: int
  minimum_s_acceleration: int
  s_curve_support: bool
  home_type: str
  homing_velocity: float
  index_velocity: float
  homing_short_move: int
  home_offset: float
  positive_limit: bool
  negative_limit: bool
  limit_polarity: int
  invert_axis_direction: bool
  default_positive_direction: bool
  moving_current_percentage: int
  holding_current_percentage: int
  loading_current_percentage: int
  moving_overload_limit: int
  mode_enable_limits: bool
  mode_enable_step_and_direction: bool
  mode_enable_position_correction: bool
  mode_enable_motor_slave_to_encoder: bool
  coarse_position_error_window: int
  fine_position_error_window: int
  gain: int
  encoder_to_motor_tick_ratio: float
  backlash_compensation: int
  motor_response_time: int
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_element(cls, element: ET.Element, default_polarity: Optional[int] = None) -> "AxisConfig":
    r = _XmlScalars(_leaf_scalars(element))
    pol = r.integer_or("LimitPolarity", default_polarity) if default_polarity is not None else r.integer("LimitPolarity")
    return cls(
      motion_name=r.text("MotionName"),
      config_version=r.integer("ConfigVersion"),
      motor_type=r.integer("MotorType"),
      comm_index=r.integer("CommIndex"),
      controller_index=r.integer("ControllerIndex"),
      axis_index=r.integer("AxisIndex"),
      enabled=r.boolean("Enabled"),
      max_velocity=r.floating("MaxVelocity"),
      max_acceleration=r.floating("MaxAcceleration"),
      max_deceleration=r.floating("MaxDeceleration"),
      max_s_acceleration=r.integer("MaxSAcceleration"),
      moderate_acceleration=r.floating("ModerateAccleration", "ModerateAcceleration"),
      minimum_acceleration=r.floating("MinimumAcceleration"),
      moderate_s_acceleration=r.integer("ModerateSAcceleration"),
      minimum_s_acceleration=r.integer("MinimumSAcceleration"),
      s_curve_support=r.boolean("SCurveSupport"),
      home_type=r.text("HomeType"),
      homing_velocity=r.floating("HomingVelocity"),
      index_velocity=r.floating("IndexVelocity"),
      homing_short_move=r.integer("HomingShortMove"),
      home_offset=r.floating("HomeOffset"),
      positive_limit=r.boolean("PositiveLimit"),
      negative_limit=r.boolean("NegativeLimit"),
      limit_polarity=pol,
      invert_axis_direction=r.boolean("InvertAxisDirection"),
      default_positive_direction=r.boolean("DefaultPositiveDirection"),
      moving_current_percentage=r.integer("MovingCurrentPercentage"),
      holding_current_percentage=r.integer("HoldingCurrentPercentage"),
      loading_current_percentage=r.integer("LoadingCurrentPercentage"),
      moving_overload_limit=r.integer("MovingOverloadLimit"),
      mode_enable_limits=r.boolean("Mode_EnableLimits"),
      mode_enable_step_and_direction=r.boolean("Mode_EnableStepAndDirection"),
      mode_enable_position_correction=r.boolean("Mode_EnablePositionCorrection"),
      mode_enable_motor_slave_to_encoder=r.boolean("Mode_EnableMotorSlaveToEncoder"),
      coarse_position_error_window=r.integer("CoursePositionErrorWindow", "CoarsePositionErrorWindow"),
      fine_position_error_window=r.integer("FinePositionErrorWindow"),
      gain=r.integer("Gain"),
      encoder_to_motor_tick_ratio=r.floating("EncoderToMotorTickRatio"),
      backlash_compensation=r.integer("BacklashCompensation"),
      motor_response_time=r.integer("MotorResponseTime"),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class LinearAxisConfig(AxisConfig):
  min_position: float = 0.0
  max_position: float = 100.0
  mm_per_encoder_tick: float = 0.01

  @classmethod
  def from_element(cls, element: ET.Element, default_polarity: Optional[int] = 0) -> "LinearAxisConfig":
    base = AxisConfig.from_element(element, default_polarity=default_polarity)
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      **{k: v for k, v in asdict(base).items()},
      min_position=r.floating("MinPosition"),
      max_position=r.floating("MaxPosition"),
      mm_per_encoder_tick=r.floating("MMPerEncoderTick"),
    )


@dataclass
class GalvoConfig:
  config_version: int
  controller_index: int
  position_error_window: int
  velocity_error_window: int
  big_move_delay: float
  min_voltage: float
  max_voltage: float
  invert_voltage: bool
  enabled: bool
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_element(cls, element: ET.Element) -> "GalvoConfig":
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      config_version=r.integer("ConfigVersion"),
      controller_index=r.integer("ControllerIndex"),
      position_error_window=r.integer("PositionErrorWindow"),
      velocity_error_window=r.integer("VelocityErrorWindow"),
      big_move_delay=r.integer("BigMoveDelayMS") / 1000.0,
      min_voltage=r.floating("MinVoltage"),
      max_voltage=r.floating("MaxVoltage"),
      invert_voltage=r.boolean("InvertVoltage"),
      enabled=r.boolean("Enabled"),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass(frozen=True)
class GalvoMagnificationCalibration:
  center_voltage: float
  frame_size_volts: float


@dataclass(frozen=True)
class GalvoAxisOpticalCalibration:
  magnifications: Dict[int, GalvoMagnificationCalibration]
  logical_filter_offsets: Dict[int, float]
  laser_center_voltage: float
  uv_laser_center_voltage: float


@dataclass(frozen=True)
class GalvoOpticalCalibration:
  x: GalvoAxisOpticalCalibration
  y: GalvoAxisOpticalCalibration
  source_path: Optional[str] = None


@dataclass
class ExternalCameraControlConfig:
  config_version: int
  enabled: bool
  invert_busy: bool
  invert_integration: bool
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_element(cls, element: ET.Element) -> "ExternalCameraControlConfig":
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      config_version=r.integer("ConfigVersion"),
      enabled=r.boolean("Enabled"),
      invert_busy=r.boolean("InvertBusy"),
      invert_integration=r.boolean("InvertIntegration"),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class FilterMapEntry:
  logical_number: int
  physical_number: int
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_element(cls, element: ET.Element) -> "FilterMapEntry":
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      logical_number=r.integer("LogicalNumber"),
      physical_number=r.integer("PhysicalNumber"),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class FilterWheelConfig(AxisConfig):
  encoder_ticks_per_revolution: int = 8000
  number_of_filters: int = 4
  filter_map: List[FilterMapEntry] = field(default_factory=list)

  @classmethod
  def from_element(cls, element: ET.Element, default_polarity: Optional[int] = None) -> "FilterWheelConfig":
    base = AxisConfig.from_element(element, default_polarity=default_polarity)
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      **{k: v for k, v in asdict(base).items()},
      encoder_ticks_per_revolution=r.integer("NumberOfEncoderTickPerRev"),
      number_of_filters=r.integer("NumberOfFilters"),
      filter_map=[
        FilterMapEntry.from_element(c) for c in element if _xml_local_name(c.tag) == "FilterMap"
      ],
    )


@dataclass
class AnalogInputConfig:
  config_version: int
  controller_index: int
  channel: int
  enabled: bool
  invert: bool
  io_name: str
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_element(cls, element: ET.Element) -> "AnalogInputConfig":
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      config_version=r.integer("ConfigVersion"),
      controller_index=r.integer("ControllerIndex"),
      channel=r.integer("Channel"),
      enabled=r.boolean("Enabled"),
      invert=r.boolean("Invert"),
      io_name=r.text("IOName"),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class DigitalIOConfig:
  config_version: int
  io_type: str
  bit_index: int
  invert: bool
  enabled: bool
  io_name: str
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_element(cls, element: ET.Element) -> "DigitalIOConfig":
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      config_version=r.integer("ConfigVersion"),
      io_type=r.text("IOType"),
      bit_index=r.integer("BitIndex"),
      invert=r.boolean("Invert"),
      enabled=r.boolean("Enabled"),
      io_name=r.text("IOName"),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class LightingIOConfig:
  config_version: int
  controller_index: int
  channel: int
  enabled: bool
  invert: bool
  io_name: str
  min_voltage: float
  max_voltage: float
  delay: float
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_element(cls, element: ET.Element) -> "LightingIOConfig":
    r = _XmlScalars(_leaf_scalars(element))
    return cls(
      config_version=r.integer("ConfigVersion"),
      controller_index=r.integer("ControllerIndex"),
      channel=r.integer("Channel"),
      enabled=r.boolean("Enabled"),
      invert=r.boolean("Invert"),
      io_name=r.text("IOName"),
      min_voltage=r.floating("MinVoltage"),
      max_voltage=r.floating("MaxVoltage"),
      delay=r.integer("DelayMS") / 1000.0,
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class IOConfig:
  analog_ins: List[AnalogInputConfig]
  digital_ios: List[DigitalIOConfig]
  lighting_ios: List[LightingIOConfig]

  @classmethod
  def from_element(cls, element: ET.Element) -> "IOConfig":
    analog_ins, digital_ios, lighting_ios = [], [], []
    for child in element:
      name = _xml_local_name(child.tag)
      if name == "AnalogIns":
        analog_ins.append(AnalogInputConfig.from_element(child))
      elif name == "DigitalIOs":
        digital_ios.append(DigitalIOConfig.from_element(child))
      elif name == "LightingIOs":
        lighting_ios.append(LightingIOConfig.from_element(child))
    return cls(analog_ins=analog_ins, digital_ios=digital_ios, lighting_ios=lighting_ios)


@dataclass
class CeligoHardwareConfig:
  x_axis: Optional[LinearAxisConfig] = None
  y_axis: Optional[LinearAxisConfig] = None
  z_axis: Optional[LinearAxisConfig] = None
  x_galvo: Optional[GalvoConfig] = None
  y_galvo: Optional[GalvoConfig] = None
  external_camera_control: Optional[ExternalCameraControlConfig] = None
  beam_expander: Optional[AxisConfig] = None
  camera_filter_wheel: Optional[FilterWheelConfig] = None
  dichroic_filter_wheel: Optional[FilterWheelConfig] = None
  door: Optional[AxisConfig] = None
  excitation_filter_wheel: Optional[FilterWheelConfig] = None
  excitation_nd_filter_wheel: Optional[FilterWheelConfig] = None
  laser_attenuator: Optional[AxisConfig] = None
  laser_nd_filter_wheel: Optional[FilterWheelConfig] = None
  magnification_changer: Optional[FilterWheelConfig] = None
  io: Optional[IOConfig] = None
  source_path: Optional[str] = None

  @classmethod
  def from_xml(cls, path: str) -> "CeligoHardwareConfig":
    root = ET.parse(path).getroot()
    body = root
    for el in root.iter():
      tags = {_xml_local_name(c.tag) for c in el}
      if "XAxis" in tags or "YAxis" in tags:
        body = el
        break
    hw = cls(source_path=os.path.abspath(path))
    for child in body:
      name = _xml_local_name(child.tag)
      if name == "XAxis":
        hw.x_axis = LinearAxisConfig.from_element(child)
      elif name == "YAxis":
        hw.y_axis = LinearAxisConfig.from_element(child)
      elif name == "ZSingleAxis":
        hw.z_axis = LinearAxisConfig.from_element(child)
      elif name == "XGalvo":
        hw.x_galvo = GalvoConfig.from_element(child)
      elif name == "YGalvo":
        hw.y_galvo = GalvoConfig.from_element(child)
      elif name == "ExternalCameraControl":
        hw.external_camera_control = ExternalCameraControlConfig.from_element(child)
      elif name == "BeamExpander":
        hw.beam_expander = AxisConfig.from_element(child)
      elif name == "CameraFilterWheel":
        hw.camera_filter_wheel = FilterWheelConfig.from_element(child)
      elif name == "DichroicFilterWheel":
        hw.dichroic_filter_wheel = FilterWheelConfig.from_element(child)
      elif name == "Door":
        hw.door = AxisConfig.from_element(child)
      elif name == "ExcitationFilterWheel":
        hw.excitation_filter_wheel = FilterWheelConfig.from_element(child)
      elif name == "ExcitationNDFilterWheel":
        hw.excitation_nd_filter_wheel = FilterWheelConfig.from_element(child)
      elif name == "LaserAttenuator":
        hw.laser_attenuator = AxisConfig.from_element(child)
      elif name == "LaserNDFilterWheel":
        hw.laser_nd_filter_wheel = FilterWheelConfig.from_element(child)
      elif name == "MagChanger":
        hw.magnification_changer = FilterWheelConfig.from_element(child)
      elif name == "IOConfiguration":
        hw.io = IOConfig.from_element(child)
    return hw


@dataclass
class ChannelDescriptor:
  name: str
  fixed_type: str
  description: str
  guid: str
  calibration_index: int
  channel_key: str
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class IlluminationChannelConfig:
  name: str
  display_name: str
  logical_filter: int
  bit_value: Optional[int]
  intensity_percent: float
  lighting_io_name: str
  strobe: bool
  z_offset_to_brightfield_mm: float
  mm_per_pixel_x_correction_to_brightfield: float
  mm_per_pixel_y_correction_to_brightfield: float


@dataclass
class Calibrated2DPolynomialTransform:
  forward: Dict[str, Tuple[float, float]]
  reverse: Dict[str, Tuple[float, float]]
  order: int
  successful: Optional[bool] = None
  source_path: Optional[str] = None

  @classmethod
  def identity(cls, mm_per_volt: float = 1.3) -> "Calibrated2DPolynomialTransform":
    inv = 1.0 / mm_per_volt
    zero_terms = {
      "OffsetTerm": (0.0, 0.0),
      "QuadraticXTerm": (0.0, 0.0),
      "CrossTerm": (0.0, 0.0),
      "QuadraticYTerm": (0.0, 0.0),
      "CubicXTerm": (0.0, 0.0),
      "CubicYTerm": (0.0, 0.0),
      "QuadraticXLinearYTerm": (0.0, 0.0),
      "QuadraticYLinearXTerm": (0.0, 0.0),
    }
    fwd = dict(zero_terms)
    fwd["LinearXTerm"] = (mm_per_volt, 0.0)
    fwd["LinearYTerm"] = (0.0, mm_per_volt)
    rev = dict(zero_terms)
    rev["LinearXTerm"] = (inv, 0.0)
    rev["LinearYTerm"] = (0.0, inv)
    return cls(forward=fwd, reverse=rev, order=3, successful=True)

  @staticmethod
  def _terms(direction_element: ET.Element) -> Dict[str, Tuple[float, float]]:
    terms: Dict[str, Tuple[float, float]] = {}
    for term in direction_element:
      name = _xml_local_name(term.tag)
      x = y = 0.0
      for comp in term:
        cn = _xml_local_name(comp.tag)
        if cn == "X":
          x = float(comp.text) if comp.text else 0.0
        elif cn == "Y":
          y = float(comp.text) if comp.text else 0.0
      terms[name] = (x, y)
    return terms

  @classmethod
  def from_element(cls, element: ET.Element) -> "Calibrated2DPolynomialTransform":
    type_name = _xml_local_name(element.tag).lower()
    forward = reverse = None
    successful = None
    for el in element:
      name = _xml_local_name(el.tag)
      if name == "Forward":
        forward = cls._terms(el)
      elif name == "Reverse":
        reverse = cls._terms(el)
      elif name == "LastGalvoCalSuccessful" and el.text:
        successful = el.text.strip().lower() == "true"
    if forward is None or reverse is None:
      raise ValueError("Galvo transform requires Forward and Reverse")
    return cls(
      forward=forward,
      reverse=reverse,
      order=2 if "quadratic" in type_name else 3,
      successful=successful,
    )


@dataclass
class CalibrationConfig:
  microns_per_pixel_x: float
  microns_per_pixel_y: float
  image_width_pixels: int
  image_height_pixels: int
  image_to_stage_theta_radians: float
  galvo_to_stage_theta_radians: float
  calibrated_plate_corner_x: float
  calibrated_plate_corner_y: float
  calibrated_plate_to_stage_theta_radians: float
  stage_x_scale: float
  stage_y_scale: float
  stage_shear: float
  stage_x_shear_offset: float
  stage_y_shear_offset: float
  calibrated_z_position: float
  calibrated_z_glass_plate_delta: float
  z_plane_x_coeff: float
  z_plane_y_coeff: float
  source_path: Optional[str] = None
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_xml(cls, path: str) -> "CalibrationConfig":
    r = _XmlScalars(_all_leaf_scalars(ET.parse(path).getroot()))
    return cls(
      microns_per_pixel_x=r.floating("MicronsPerPixelX"),
      microns_per_pixel_y=r.floating("MicronsPerPixelY"),
      image_width_pixels=r.integer("ImageWidthPixels"),
      image_height_pixels=r.integer("ImageHeightPixels"),
      image_to_stage_theta_radians=r.floating("ImageToStageThetaRadians"),
      galvo_to_stage_theta_radians=r.floating("GalvoToStageThetaRadians"),
      calibrated_plate_corner_x=r.floating("CalibratedPlateCornerX"),
      calibrated_plate_corner_y=r.floating("CalibratedPlateCornerY"),
      calibrated_plate_to_stage_theta_radians=r.floating("CalibratedPlateToStageThetaRadians"),
      stage_x_scale=r.floating("StageXScale"),
      stage_y_scale=r.floating("StageYScale"),
      stage_shear=r.floating("StageShear"),
      stage_x_shear_offset=r.floating("StageXShearOffset"),
      stage_y_shear_offset=r.floating("StageYShearOffset"),
      calibrated_z_position=r.floating("CalibratedZPosition"),
      calibrated_z_glass_plate_delta=r.floating("CalibratedZGlassPlateDelta"),
      z_plane_x_coeff=r.floating("ZPlaneXCoeff"),
      z_plane_y_coeff=r.floating("ZPlaneYCoeff"),
      source_path=os.path.abspath(path),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class HardwareDefaultConfig:
  default_calibrated_z: float
  default_plate_x_corner_stage_coordinate: float
  default_plate_y_corner_stage_coordinate: float
  default_x_field_of_view_mm: float
  default_y_field_of_view_mm: float
  default_x_galvo_mm_per_volt: float
  default_y_galvo_mm_per_volt: float
  source_path: Optional[str] = None
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_xml(cls, path: str) -> "HardwareDefaultConfig":
    r = _XmlScalars(_all_leaf_scalars(ET.parse(path).getroot()))
    return cls(
      default_calibrated_z=r.floating("DefaultCalibratedZ"),
      default_plate_x_corner_stage_coordinate=r.floating("DefaultPlateXCornerStageCoordinate"),
      default_plate_y_corner_stage_coordinate=r.floating("DefaultPlateYCornerStageCoordinate"),
      default_x_field_of_view_mm=r.floating("DefaultXFieldOfViewMM"),
      default_y_field_of_view_mm=r.floating("DefaultYFieldOfViewMM"),
      default_x_galvo_mm_per_volt=r.floating("DefaultXGalvoMMPerVolt"),
      default_y_galvo_mm_per_volt=r.floating("DefaultYGalvoMMPerVolt"),
      source_path=os.path.abspath(path),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class NavigationConfig:
  frame_overlap_x_mm: float
  frame_overlap_y_mm: float
  max_galvo_deflection_x_mm: float
  max_galvo_deflection_y_mm: float
  source_path: Optional[str] = None
  unrecognized_fields: Dict[str, str] = field(default_factory=dict)

  @classmethod
  def from_xml(cls, path: str) -> "NavigationConfig":
    r = _XmlScalars(_all_leaf_scalars(ET.parse(path).getroot()))
    return cls(
      frame_overlap_x_mm=r.floating("FrameOverlapXMM"),
      frame_overlap_y_mm=r.floating("FrameOverlapYMM"),
      max_galvo_deflection_x_mm=r.floating("MaxGalvoDeflectionXMM"),
      max_galvo_deflection_y_mm=r.floating("MaxGalvoDeflectionYMM"),
      source_path=os.path.abspath(path),
      unrecognized_fields=r.unrecognized(),
    )


@dataclass
class PlateFocusMap:
  """Calibrated Z surface across a plate (Section 6.7.4 Plate Map)."""

  plate_profile_name: str
  points_xy_z_mm: List[Tuple[float, float, float]] = field(default_factory=list)
  plane_coeffs: Tuple[float, float, float] = (0.0, 0.0, 2.6)  # z = a*x + b*y + c

  def predict_z(self, sample_x_mm: float, sample_y_mm: float) -> float:
    a, b, c = self.plane_coeffs
    return a * sample_x_mm + b * sample_y_mm + c


@dataclass
class CeligoConfig:
  hardware: CeligoHardwareConfig
  channel_descriptors: List[ChannelDescriptor]
  channels_by_magnification: Dict[int, Dict[str, IlluminationChannelConfig]]
  calibration: CalibrationConfig
  hardware_defaults: HardwareDefaultConfig
  galvo_calibrations: Dict[int, Calibrated2DPolynomialTransform]
  galvo_optical_calibration: GalvoOpticalCalibration
  navigation: NavigationConfig
  magnification: int = 3
  camera_backend_preference: str = "auto"  # "auto" | "lumenera" | "avt_pike" | "simulated"
  plate_focus_maps: Dict[str, PlateFocusMap] = field(default_factory=dict)

  @property
  def channels(self) -> Dict[str, IlluminationChannelConfig]:
    return self.channels_by_magnification[self.magnification]

  @classmethod
  def factory_default(cls, magnification: int = 3, camera_backend: str = "auto") -> "CeligoConfig":
    """Construct a complete baseline Celigo 5-channel configuration (no vendor PC needed!)."""
    hw = CeligoHardwareConfig(
      x_axis=LinearAxisConfig(
        motion_name="X Axis",
        config_version=1001,
        motor_type=0,
        comm_index=1,
        controller_index=0,
        axis_index=1,
        enabled=True,
        max_velocity=45.0,
        max_acceleration=45.0,
        max_deceleration=45.0,
        max_s_acceleration=0,
        moderate_acceleration=10.0,
        minimum_acceleration=5.0,
        moderate_s_acceleration=4,
        minimum_s_acceleration=1,
        s_curve_support=True,
        home_type="Normal_Accurate",
        homing_velocity=15.0,
        index_velocity=3.0,
        homing_short_move=2000,
        home_offset=-18.0,
        positive_limit=True,
        negative_limit=True,
        limit_polarity=0,
        invert_axis_direction=False,
        default_positive_direction=True,
        moving_current_percentage=65,
        holding_current_percentage=35,
        loading_current_percentage=55,
        moving_overload_limit=10,
        mode_enable_limits=True,
        mode_enable_step_and_direction=False,
        mode_enable_position_correction=True,
        mode_enable_motor_slave_to_encoder=False,
        coarse_position_error_window=100,
        fine_position_error_window=1,
        gain=5,
        encoder_to_motor_tick_ratio=256.0,
        backlash_compensation=10,
        motor_response_time=2,
        min_position=3.0,
        max_position=125.0,
        mm_per_encoder_tick=0.0127,
      ),
      y_axis=LinearAxisConfig(
        motion_name="Y Axis",
        config_version=1001,
        motor_type=0,
        comm_index=2,
        controller_index=0,
        axis_index=2,
        enabled=True,
        max_velocity=40.0,
        max_acceleration=40.0,
        max_deceleration=40.0,
        max_s_acceleration=0,
        moderate_acceleration=10.0,
        minimum_acceleration=5.0,
        moderate_s_acceleration=4,
        minimum_s_acceleration=1,
        s_curve_support=True,
        home_type="Normal_Accurate",
        homing_velocity=15.0,
        index_velocity=3.0,
        homing_short_move=2000,
        home_offset=71.75,
        positive_limit=True,
        negative_limit=True,
        limit_polarity=0,
        invert_axis_direction=True,
        default_positive_direction=True,
        moving_current_percentage=65,
        holding_current_percentage=35,
        loading_current_percentage=55,
        moving_overload_limit=10,
        mode_enable_limits=True,
        mode_enable_step_and_direction=False,
        mode_enable_position_correction=True,
        mode_enable_motor_slave_to_encoder=False,
        coarse_position_error_window=100,
        fine_position_error_window=1,
        gain=5,
        encoder_to_motor_tick_ratio=256.0,
        backlash_compensation=10,
        motor_response_time=2,
        min_position=4.0,
        max_position=85.5,
        mm_per_encoder_tick=0.0127,
      ),
      z_axis=LinearAxisConfig(
        motion_name="Z Axis",
        config_version=1001,
        motor_type=0,
        comm_index=3,
        controller_index=0,
        axis_index=3,
        enabled=True,
        max_velocity=10.0,
        max_acceleration=10.0,
        max_deceleration=10.0,
        max_s_acceleration=0,
        moderate_acceleration=0.07,
        minimum_acceleration=0.07,
        moderate_s_acceleration=4,
        minimum_s_acceleration=1,
        s_curve_support=False,
        home_type="NormalWithHardstopCheck",
        homing_velocity=4.0,
        index_velocity=0.15,
        homing_short_move=2000,
        home_offset=0.05,
        positive_limit=False,
        negative_limit=True,
        limit_polarity=0,
        invert_axis_direction=False,
        default_positive_direction=True,
        moving_current_percentage=25,
        holding_current_percentage=10,
        loading_current_percentage=25,
        moving_overload_limit=10,
        mode_enable_limits=True,
        mode_enable_step_and_direction=False,
        mode_enable_position_correction=True,
        mode_enable_motor_slave_to_encoder=False,
        coarse_position_error_window=20,
        fine_position_error_window=1,
        gain=5,
        encoder_to_motor_tick_ratio=32.0,
        backlash_compensation=0,
        motor_response_time=2,
        min_position=0.0,
        max_position=6.5,
        mm_per_encoder_tick=0.000396875,
      ),
      x_galvo=GalvoConfig(
        config_version=1000,
        controller_index=0,
        position_error_window=20,
        velocity_error_window=20,
        big_move_delay=0.02,
        min_voltage=0.0,
        max_voltage=10.0,
        invert_voltage=True,
        enabled=True,
      ),
      y_galvo=GalvoConfig(
        config_version=1000,
        controller_index=0,
        position_error_window=20,
        velocity_error_window=20,
        big_move_delay=0.02,
        min_voltage=0.0,
        max_voltage=10.0,
        invert_voltage=False,
        enabled=True,
      ),
      external_camera_control=ExternalCameraControlConfig(
        config_version=1000, enabled=True, invert_busy=True, invert_integration=True
      ),
      dichroic_filter_wheel=FilterWheelConfig(
        motion_name="Dichroic Filter Wheel",
        config_version=1001,
        motor_type=0,
        comm_index=4,
        controller_index=0,
        axis_index=4,
        enabled=True,
        max_velocity=30000.0,
        max_acceleration=5000.0,
        max_deceleration=5000.0,
        max_s_acceleration=0,
        moderate_acceleration=1000.0,
        minimum_acceleration=1000.0,
        moderate_s_acceleration=4,
        minimum_s_acceleration=1,
        s_curve_support=False,
        home_type="Filter_Accurate",
        homing_velocity=5000.0,
        index_velocity=600.0,
        homing_short_move=2000,
        home_offset=20.0,
        positive_limit=False,
        negative_limit=True,
        limit_polarity=1,
        invert_axis_direction=False,
        default_positive_direction=True,
        moving_current_percentage=80,
        holding_current_percentage=30,
        loading_current_percentage=30,
        moving_overload_limit=10,
        mode_enable_limits=False,
        mode_enable_step_and_direction=False,
        mode_enable_position_correction=True,
        mode_enable_motor_slave_to_encoder=False,
        coarse_position_error_window=20,
        fine_position_error_window=1,
        gain=5,
        encoder_to_motor_tick_ratio=25.6,
        backlash_compensation=0,
        motor_response_time=2,
        encoder_ticks_per_revolution=8000,
        number_of_filters=4,
        filter_map=[
          FilterMapEntry(logical_number=2, physical_number=1),
          FilterMapEntry(logical_number=3, physical_number=2),
          FilterMapEntry(logical_number=4, physical_number=3),
          FilterMapEntry(logical_number=1, physical_number=4),
          FilterMapEntry(logical_number=5, physical_number=4),
        ],
      ),
      io=IOConfig(
        analog_ins=[
          AnalogInputConfig(1000, 0, 0, True, False, "Thermistat"),
          AnalogInputConfig(1000, 0, 1, True, False, "HWAFSignal"),
        ],
        digital_ios=[
          DigitalIOConfig(1000, "Out", 0, False, True, "FLBit0"),
          DigitalIOConfig(1000, "Out", 1, False, True, "FLBit1"),
          DigitalIOConfig(1000, "Out", 2, False, True, "FLOnOff"),
        ],
        lighting_ios=[
          LightingIOConfig(1000, 0, 0, True, False, "eBrightFieldIntensity", 0.0, 10.0, 0.0),
          LightingIOConfig(1000, 0, 1, True, False, "eHWAFIntensity", 0.0, 10.0, 0.0),
          LightingIOConfig(1000, 0, 2, True, False, "eFluorescentIntensity", 0.0, 10.0, 0.0),
        ],
      ),
    )

    channels = {
      "brightfield": IlluminationChannelConfig(
        "brightfield", "Brightfield", 1, None, 80.0, "eBrightFieldIntensity", False, 0.0, 1.0, 1.0
      ),
      "green": IlluminationChannelConfig(
        "green", "Green 483/536", 2, 1, 80.0, "eFluorescentIntensity", True, -0.019, 1.0002, 1.0005
      ),
      "red": IlluminationChannelConfig(
        "red", "Red 531/629", 3, 2, 80.0, "eFluorescentIntensity", True, -0.051, 1.0009, 1.0013
      ),
      "blue": IlluminationChannelConfig(
        "blue", "Blue 377/447", 4, 0, 35.0, "eFluorescentIntensity", True, -0.036, 1.0009, 1.0013
      ),
      "far_red": IlluminationChannelConfig(
        "far_red", "Far Red 632/692", 5, 3, 80.0, "eFluorescentIntensity", True, -0.085, 1.0019, 1.0022
      ),
    }

    galvo_cal = {f: Calibrated2DPolynomialTransform.identity(1.315) for f in (1, 2, 3, 4, 5)}
    galvo_opt = GalvoOpticalCalibration(
      x=GalvoAxisOpticalCalibration(
        magnifications={3: GalvoMagnificationCalibration(5.0, 0.803)},
        logical_filter_offsets={1: 0.0, 2: -0.005, 3: -0.005, 4: -0.005, 5: -0.0026},
        laser_center_voltage=1.639,
        uv_laser_center_voltage=0.168,
      ),
      y=GalvoAxisOpticalCalibration(
        magnifications={3: GalvoMagnificationCalibration(5.0, 0.7815)},
        logical_filter_offsets={1: 0.0, 2: -0.0019, 3: 0.0, 4: 0.0019, 5: -0.001},
        laser_center_voltage=1.604,
        uv_laser_center_voltage=0.046,
      ),
    )

    return cls(
      hardware=hw,
      channel_descriptors=[
        ChannelDescriptor("BrightField Default", "BF_Default", "Brightfield", "bf", 0, "BF_Default"),
        ChannelDescriptor("Fluorescent Default", "FL_Default", "Fluorescence", "fl", 0, "FL_Default"),
      ],
      channels_by_magnification={3: channels, 5: channels, 10: channels, 20: channels},
      calibration=CalibrationConfig(
        microns_per_pixel_x=1.05456,
        microns_per_pixel_y=1.05444,
        image_width_pixels=2048,
        image_height_pixels=2048,
        image_to_stage_theta_radians=0.0,
        galvo_to_stage_theta_radians=0.0,
        calibrated_plate_corner_x=0.0,
        calibrated_plate_corner_y=0.0,
        calibrated_plate_to_stage_theta_radians=0.0,
        stage_x_scale=1.0,
        stage_y_scale=1.0,
        stage_shear=0.0,
        stage_x_shear_offset=0.0,
        stage_y_shear_offset=0.0,
        calibrated_z_position=2.609,
        calibrated_z_glass_plate_delta=-1.78,
        z_plane_x_coeff=0.0,
        z_plane_y_coeff=0.0,
      ),
      hardware_defaults=HardwareDefaultConfig(
        default_calibrated_z=2.5654,
        default_plate_x_corner_stage_coordinate=2.159,
        default_plate_y_corner_stage_coordinate=3.492,
        default_x_field_of_view_mm=2.15,
        default_y_field_of_view_mm=2.15,
        default_x_galvo_mm_per_volt=1.3,
        default_y_galvo_mm_per_volt=1.3,
      ),
      galvo_calibrations=galvo_cal,
      galvo_optical_calibration=galvo_opt,
      navigation=NavigationConfig(
        frame_overlap_x_mm=0.1,
        frame_overlap_y_mm=0.1,
        max_galvo_deflection_x_mm=4.5,
        max_galvo_deflection_y_mm=4.5,
      ),
      magnification=magnification,
      camera_backend_preference=camera_backend,
    )

  @classmethod
  def from_install(cls, install_dir: str, magnification: int = 3) -> "CeligoConfig":
    """Load configuration from vendor ConfigFiles XML directory."""
    root = install_dir
    if os.path.isfile(root) and os.path.basename(root).lower() == _HARDWARE_CONFIG_FILENAME.lower():
      hw_path = root
    else:
      hw_path = None
      for sub in _CONFIG_SUBDIRECTORIES:
        cand = os.path.join(root, sub, _HARDWARE_CONFIG_FILENAME)
        if os.path.isfile(cand):
          hw_path = cand
          break
      if hw_path is None:
        raise FileNotFoundError(f"Could not find {_HARDWARE_CONFIG_FILENAME} in {install_dir}")
    cfg_dir = os.path.dirname(os.path.abspath(hw_path))
    by_lower = {f.lower(): os.path.join(cfg_dir, f) for f in os.listdir(cfg_dir)}

    def req(name: str) -> str:
      p = by_lower.get(name.lower())
      if p is None:
        raise FileNotFoundError(f"Missing {name} in {cfg_dir}")
      return p

    leap_root = ET.parse(req("leaphardwarecalibration.config")).getroot()
    # Parse illumination channels
    channels_by_mag: Dict[int, Dict[str, IlluminationChannelConfig]] = {}
    mags = {
      int(t[len("VoltageMag") : -1])
      for el in leap_root.iter()
      for t in (_xml_local_name(el.tag),)
      if t.startswith("VoltageMag") and t.endswith("X") and t[len("VoltageMag") : -1].isdigit()
    }
    for m in sorted(mags) or [3]:
      vtag = f"VoltageMag{m}X"
      ch_map: Dict[str, IlluminationChannelConfig] = {}
      for el in leap_root.iter():
        ename = _xml_local_name(el.tag)
        if ename not in ("BFVoltageCal", "FLLight"):
          continue
        sc = _all_leaf_scalars(el)
        dname = "Brightfield" if ename == "BFVoltageCal" else sc.get("Name", "")
        norm = dname.lower().replace("-", " ")
        cname = (
          "brightfield"
          if norm.startswith("brightfield")
          else "far_red"
          if norm.startswith("far red")
          else next((n for n in ("green", "red", "blue") if norm.startswith(n)), norm.replace(" ", "_"))
        )
        ch_map[cname] = IlluminationChannelConfig(
          name=cname,
          display_name=dname,
          logical_filter=int(sc["LogicalFilter"]),
          bit_value=None if ename == "BFVoltageCal" else int(sc["BitValue"]),
          intensity_percent=float(sc.get(vtag, 80.0)),
          lighting_io_name="eBrightFieldIntensity" if ename == "BFVoltageCal" else "eFluorescentIntensity",
          strobe=(ename == "FLLight"),
          z_offset_to_brightfield_mm=float(sc.get("CalibratedZOffsetToBFMM", "0")),
          mm_per_pixel_x_correction_to_brightfield=float(sc.get("CalibratedMMPerPixelXCorrectionToBF", "1")),
          mm_per_pixel_y_correction_to_brightfield=float(sc.get("CalibratedMMPerPixelYCorrectionToBF", "1")),
        )
      channels_by_mag[m] = ch_map

    # Parse galvo optical calibration
    galvo_axes: Dict[str, GalvoAxisOpticalCalibration] = {}
    for el in leap_root.iter():
      ename = _xml_local_name(el.tag)
      if ename not in ("XGalvo", "YGalvo"):
        continue
      mags_cal: Dict[int, GalvoMagnificationCalibration] = {}
      offsets: Dict[int, float] = {}
      l_cv = uv_cv = 0.0
      for child in el:
        cn = _xml_local_name(child.tag)
        if cn.startswith("ImageCenter") and cn.endswith("X") and cn[11:-1].isdigit():
          sc = _all_leaf_scalars(child)
          mags_cal[int(cn[11:-1])] = GalvoMagnificationCalibration(
            float(sc["CenterVoltage"]), float(sc["FrameSizeVolts"])
          )
        elif cn == "LogicalFilterCenterVoltageOffset":
          sc = _all_leaf_scalars(child)
          if "LogicalNumber" in sc and "CenterVoltageOffset" in sc:
            offsets[int(sc["LogicalNumber"])] = float(sc["CenterVoltageOffset"])
        elif cn == "LaserCenterVoltage" and child.text:
          l_cv = float(child.text)
        elif cn == "UVLaserCenterVoltage" and child.text:
          uv_cv = float(child.text)
      galvo_axes[ename] = GalvoAxisOpticalCalibration(mags_cal, offsets, l_cv, uv_cv)

    # Parse galvo poly calibrations
    galvo_polys: Dict[int, Calibrated2DPolynomialTransform] = {}
    g_root = ET.parse(req("GalvoCalibrationConfig.xml")).getroot()
    for s_el in g_root.iter():
      if _xml_local_name(s_el.tag) == "setting":
        key = s_el.attrib.get("key", "")
        if key.startswith("GalvoCalibrationConfig_") and key[23:].isdigit():
          t_el = next(iter(s_el), None)
          if t_el is not None:
            galvo_polys[int(key[23:])] = Calibrated2DPolynomialTransform.from_element(t_el)

    return cls(
      hardware=CeligoHardwareConfig.from_xml(hw_path),
      channel_descriptors=[],
      channels_by_magnification=channels_by_mag,
      calibration=CalibrationConfig.from_xml(req("CalibrationConfig.xml")),
      hardware_defaults=HardwareDefaultConfig.from_xml(req("HardwareDefaultConfig.xml")),
      galvo_calibrations=galvo_polys,
      galvo_optical_calibration=GalvoOpticalCalibration(
        x=galvo_axes["XGalvo"], y=galvo_axes["YGalvo"], source_path=req("leaphardwarecalibration.config")
      ),
      navigation=NavigationConfig.from_xml(req("NavigationConfig.xml")),
      magnification=magnification,
    )

  def save_json(self, path: Path | str) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(asdict(self), indent=2))
    return p

  @classmethod
  def load_json(cls, path: Path | str) -> "CeligoConfig":
    data = json.loads(Path(path).read_text())
    cfg = cls.factory_default(
      magnification=data.get("magnification", 3),
      camera_backend=data.get("camera_backend_preference", "auto"),
    )
    if "calibration" in data:
      cfg.calibration = CalibrationConfig(**data["calibration"])
    if "hardware_defaults" in data:
      cfg.hardware_defaults = HardwareDefaultConfig(**data["hardware_defaults"])
    if "navigation" in data:
      cfg.navigation = NavigationConfig(**data["navigation"])
    if "galvo_calibrations" in data:
      cfg.galvo_calibrations = {
        int(k): Calibrated2DPolynomialTransform(
          forward={tk: tuple(tv) for tk, tv in v["forward"].items()},
          reverse={tk: tuple(tv) for tk, tv in v["reverse"].items()},
          order=v["order"],
          successful=v.get("successful"),
        )
        for k, v in data["galvo_calibrations"].items()
      }
    if "channels_by_magnification" in data:
      cfg.channels_by_magnification = {
        int(m): {ck: IlluminationChannelConfig(**cv) for ck, cv in cmap.items()}
        for m, cmap in data["channels_by_magnification"].items()
      }
    if "plate_focus_maps" in data:
      cfg.plate_focus_maps = {
        k: PlateFocusMap(
          plate_profile_name=v["plate_profile_name"],
          points_xy_z_mm=[tuple(pt) for pt in v["points_xy_z_mm"]],
          plane_coeffs=tuple(v["plane_coeffs"]),
        )
        for k, v in data["plate_focus_maps"].items()
      }
    return cfg

"""Domain data structures matching Celigo v5.2 Experiments, Projects, Settings, Scans, and Results."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Literal, Optional, Tuple
import json
import uuid


ApplicationSuite = Literal[
  "Cell Counting",
  "Cell Secretion",
  "Cell Viability",
  "Colony",
  "Confluence",
  "DNA Synthesis",
  "Embryoid Body",
  "Expression Analysis",
  "Invasion and Migration",
  "Plate Reader",
  "PS Externalization",
  "Spheroid Analysis",
  "Tumorsphere",
  "Virology",
  "Organoid AI",
]

APPLICATION_CATALOG: Dict[str, List[str]] = {
  "Cell Counting": ["Direct Cell Counting", "Cell Counting + Confluence"],
  "Cell Secretion": ["Secretion 1", "Secretion 1 + Mask"],
  "Cell Viability": ["Live + Dead + Total", "Dead + Total"],
  "Colony": ["Colony 1", "Single Colony Verification", "Colony Counting: EB"],
  "Confluence": ["Confluence 1", "Wound Healing"],
  "DNA Synthesis": ["Target 1 + Mask"],
  "Embryoid Body": ["Embryoid Body", "Embryoid Body + Mask"],
  "Expression Analysis": [
    "Target 1",
    "Target 1 + 2",
    "Target 1 + 2 (Merge)",
    "Target 1 + 2 + 3",
    "Target 1 + 2 + 3 (Merge)",
    "Target 1 + 2 + 3 + 4",
    "Target 1 + Mask",
    "Target 1 + 2 + Mask",
  ],
  "Invasion and Migration": ["Spheroid Invasion", "Matrigel Invasion"],
  "Plate Reader": ["Fluorescence Intensity"],
  "PS Externalization": ["Annexin V + PI + Hoechst"],
  "Spheroid Analysis": ["Spheroid 1", "Spheroid 1 + Mask", "Organoid Multi-Zone"],
  "Tumorsphere": ["Tumorsphere 1", "Tumorsphere 1 + Mask", "Tumorsphere 1 + 2 + Mask", "Tumorsphere Migration"],
  "Virology": ["Plaque / Focus Assay"],
  "Organoid AI": ["Organoid Brightfield + FL", "Organoid Multi-Zone + Budding"],
}


def application_default_channels(suite: str, app_name: str) -> List[str]:
  if suite == "Cell Viability":
    return ["Live", "Dead", "Total"] if "Live" in app_name else ["Dead", "Total"]
  if suite == "Expression Analysis":
    channels: List[str] = []
    for n in ("1", "2", "3", "4"):
      if n in app_name:
        channels.append(f"Target {n}")
    if "Mask" in app_name or not channels:
      channels.append("Mask")
    return channels
  if suite in ("Spheroid Analysis", "Tumorsphere", "Embryoid Body", "Organoid AI"):
    if "1 + 2 + Mask" in app_name:
      return ["Target 1", "Target 2", "Mask"]
    if "+ FL" in app_name:
      return ["Brightfield", "Green FL", "Red FL"]
    if "Mask" in app_name:
      return ["Target 1", "Mask"]
    return ["Cells"]
  if suite == "Confluence":
    return ["Confluence"]
  return ["Cells"]


@dataclass
class ChannelAcquisitionConfig:
  channel_name: str
  channel_type: str = "Custom Channel"  # "Custom Channel" | "Auto Exposure/Gain Channel"
  illumination: str = "Brightfield"  # "Brightfield" | "Green 483/536" | "Red 531/629" | "Blue 377/447" | "Far Red 632/692"
  acquisition_resolution_um: int = 1  # 1 or 2
  exposure_us: int = 1500
  gain: float = 1.0
  focus_offset_um: float = 0.0
  aeag_priority: str = "Auto Exposure, Gain if necessary"
  aeag_frequency: str = "Every Scan Area"  # "Every Scan Area" | "Once for the Sample"


@dataclass
class FocusSettings:
  focus_type: str = "Image Based Auto Focus"  # "None" | "Hardware Auto Focus" | "Image Based Auto Focus" | "Plate Map"
  focus_mode: str = "Fine"  # "Fine", "CoarseAndFine", "BF-Mode1".."BF-Mode6"
  target_focal_plane: str = "Bright Focus"  # "Bright Focus" | "Dark Focus" | "Best Contrast"
  separate_focus_channel: bool = False
  separate_focus_illumination: str = "Brightfield"
  registered_well: Optional[str] = None
  registered_z_mm: Optional[float] = None
  registration_method: str = "Auto"  # "Manual" | "Auto"


@dataclass
class MotionControlSettings:
  settling_time_minutes: float = 0.0
  stage_motion: str = "Smooth"  # "Fast" | "Smooth" (Smooth S-curve default for organoids/EB!)
  plate_alignment_type: str = "None"  # "None" | "Single Well" | "Four Wells"


@dataclass
class ScanAcquisitionSettings:
  application_suite: str = "Organoid AI"
  application_name: str = "Organoid Multi-Zone + Budding"
  channels: List[ChannelAcquisitionConfig] = field(
    default_factory=lambda: [
      ChannelAcquisitionConfig(
        channel_name="Brightfield",
        illumination="Brightfield",
        acquisition_resolution_um=2,
        exposure_us=1200,
        gain=1.0,
      )
    ]
  )
  custom_class_names: List[str] = field(
    default_factory=lambda: ["Class 1", "Class 2", "Class 3", "Class 4"]
  )
  focus: FocusSettings = field(default_factory=FocusSettings)
  motion: MotionControlSettings = field(default_factory=MotionControlSettings)
  sampling_fovs: Optional[int] = None  # None => Full well
  off_axis: bool = False
  selected_wells: List[str] = field(default_factory=list)
  selected_fov_indices: Optional[List[int]] = None


@dataclass
class IdentificationSettings:
  channel_name: str = "Brightfield"
  algorithm: str = "Dark Object"  # "Brightfield" | "Fluorescence" | "FL Confluence" | "Dark Object" | "Texture" | "Organoid Multi-Zone" | "Cellpose AI"
  intensity_threshold: int = 20
  precision: str = "High"  # "Low" | "Medium" | "High"
  cell_diameter_px: int = 25
  dilation_radius_um: float = 0.0
  background_correction: bool = True
  separate_touching_objects: bool = True
  min_cluster_size_px: int = 50


@dataclass
class PreFilteringSettings:
  feature_type: str = "Brightfield"
  min_area_um2: float = 500.0
  max_area_um2: float = 2000000.0
  min_intensity: int = 0
  max_intensity: int = 255
  min_aspect_ratio: float = 0.0
  min_form_factor: float = 0.0
  min_smoothness: float = 0.0


@dataclass
class AnalysisSettings:
  name: str = "Organoid Default Settings"
  well_mask_enabled: bool = True
  well_mask_mode: str = "Automatic"  # "Automatic" | "Original"
  well_mask_percent: float = 95.0
  compute_concentration: bool = False
  sample_volume_ul: float = 100.0
  merge_channels: bool = True
  identification_by_channel: Dict[str, IdentificationSettings] = field(
    default_factory=lambda: {"Brightfield": IdentificationSettings()}
  )
  prefiltering_by_feature: Dict[str, PreFilteringSettings] = field(
    default_factory=lambda: {"Brightfield": PreFilteringSettings()}
  )


@dataclass
class GateSpec:
  gate_id: str
  plot_id: str
  gate_type: str  # "splitter" | "range" | "quadrant" | "rectangle" | "ellipse" | "polygon"
  params: Dict[str, Any]  # e.g., x_min, x_max, y_min, y_max, vertices, splitters, x, y
  output_population_ids: List[str] = field(default_factory=list)


@dataclass
class PlotSpec:
  plot_id: str
  source_population_id: str
  plot_type: str  # "Histogram Plot" | "Scatter Plot"
  x_param: str
  y_param: Optional[str] = None
  x_title: Optional[str] = None
  y_title: Optional[str] = None
  x_auto: bool = True
  x_min: float = 0.0
  x_max: float = 1000.0
  x_interval: Optional[float] = None
  x_log: bool = False
  x_log_base: float = 10.0
  y_auto: bool = True
  y_min: float = 0.0
  y_max: float = 1000.0
  y_interval: Optional[float] = None
  y_log: bool = False
  y_log_base: float = 10.0
  point_shape: str = "Ellipse"
  point_size: int = 4
  point_color: str = "#1f77b4"


@dataclass
class PopulationSpec:
  pop_id: str
  name: str
  source_label: str  # Plot name or logical expression
  color: str = "#ff0000"
  is_logical: bool = False
  logical_expression: str = ""
  assigned_classes: List[str] = field(default_factory=list)


@dataclass
class ClassificationSettings:
  name: str = "Default Classification Settings"
  plots: List[PlotSpec] = field(default_factory=list)
  gates: List[GateSpec] = field(default_factory=list)
  populations: Dict[str, PopulationSpec] = field(
    default_factory=lambda: {
      "ALL": PopulationSpec(
        pop_id="ALL",
        name="ALL",
        source_label="None",
        color="#1e64ff",
        assigned_classes=["Total"],
      )
    }
  )
  class_colors: Dict[str, str] = field(
    default_factory=lambda: {
      "Total": "#1e64ff",
      "Class 1": "#00cc44",
      "Class 2": "#ff9900",
      "Class 3": "#cc33ff",
      "Class 4": "#ff3355",
    }
  )


@dataclass
class ExportOptions:
  export_folder: str = ""
  export_images: bool = False
  stitch_images: bool = True
  image_format: str = "TIFF"  # "TIFF" | "PNG" | "JPEG" | "BMP"
  original_resolution: bool = True
  resolution_um_per_px: int = 1
  apply_rule: bool = False
  rule_measurement: str = "Total Count"
  rule_min: float = 0.0
  rule_max: float = 100000.0
  export_well_level: bool = True
  well_level_format: str = "Plate based (*.csv)"  # "Plate based (*.csv)" | "Tabular (*.csv)"
  export_object_level: bool = False
  object_level_format: str = "CSV"  # "CSV" | "FCS" | "Multiple FCS" | "ICE" | "ICE (with images)" | "ACS"
  compress_ice: bool = False
  individual_file_per_well: bool = False


@dataclass
class ExperimentRecord:
  name: str
  folder: str
  plate_profile_name: str
  scan_settings: ScanAcquisitionSettings
  analysis_settings: AnalysisSettings
  classification_settings: ClassificationSettings
  id: str = field(default_factory=lambda: str(uuid.uuid4()))

  def to_json(self) -> str:
    return json.dumps(asdict(self), indent=2)


@dataclass
class ProjectRecord:
  name: str
  plate_profile_name: str
  experiment_name: str
  description: str = ""
  export_options: ExportOptions = field(default_factory=ExportOptions)
  skip_verification: bool = False
  icon_path: Optional[str] = None
  id: str = field(default_factory=lambda: str(uuid.uuid4()))


def dataclass_from_dict(cls, data: Dict[str, Any]):
  """Reconstruct nested dataclasses cleanly from JSON dictionaries."""
  if data is None:
    return None
  if cls is ScanAcquisitionSettings:
    ch = [ChannelAcquisitionConfig(**c) for c in data.get("channels", [])]
    foc = FocusSettings(**data.get("focus", {}))
    mot = MotionControlSettings(**data.get("motion", {}))
    d = dict(data)
    d["channels"] = ch
    d["focus"] = foc
    d["motion"] = mot
    return ScanAcquisitionSettings(**d)
  if cls is AnalysisSettings:
    id_map = {k: IdentificationSettings(**v) for k, v in data.get("identification_by_channel", {}).items()}
    pf_map = {k: PreFilteringSettings(**v) for k, v in data.get("prefiltering_by_feature", {}).items()}
    d = dict(data)
    d["identification_by_channel"] = id_map
    d["prefiltering_by_feature"] = pf_map
    return AnalysisSettings(**d)
  if cls is ClassificationSettings:
    plots = [PlotSpec(**p) for p in data.get("plots", [])]
    gates = [GateSpec(**g) for g in data.get("gates", [])]
    pops = {k: PopulationSpec(**v) for k, v in data.get("populations", {}).items()}
    d = dict(data)
    d["plots"] = plots
    d["gates"] = gates
    d["populations"] = pops
    return ClassificationSettings(**d)
  return cls(**data)

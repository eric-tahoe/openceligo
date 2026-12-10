"""Tests for Flow Gating (all 6 gate types, logical expressions), 4PL growth fits, and CSV/FCS/ICE/ACS exports."""

import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
import numpy as np

from openceligo.analysis.exports import (
  export_ice_or_acs,
  export_image_array,
  export_object_level_csv,
  export_object_level_fcs,
  export_well_level_csv,
)
from openceligo.analysis.gating import evaluate_classification, evaluate_logical_expression, population_statistics
from openceligo.analysis.reporting import fit_growth_curve, four_param_logistic
from openceligo.core.models import ClassificationSettings, GateSpec, PlotSpec, PopulationSpec
from openceligo.core.plate_profiles import PLATE_PROFILE_BY_NAME


def test_all_gate_types_and_logical_populations():
  objects = [
    {"Object ID": 1, "Area (um^2)": 100.0, "Mean Intensity": 20.0, "Smoothness": 0.9},
    {"Object ID": 2, "Area (um^2)": 500.0, "Mean Intensity": 160.0, "Smoothness": 0.95},
    {"Object ID": 3, "Area (um^2)": 800.0, "Mean Intensity": 180.0, "Smoothness": 0.6},
    {"Object ID": 4, "Area (um^2)": 950.0, "Mean Intensity": 40.0, "Smoothness": 0.85},
  ]
  cs = ClassificationSettings(
    plots=[
      PlotSpec("p1", "ALL", "Histogram Plot", "Area (um^2)"),
      PlotSpec("p2", "ALL", "Scatter Plot", "Area (um^2)", "Mean Intensity"),
      PlotSpec("p3", "ALL", "Scatter Plot", "Area (um^2)", "Mean Intensity"),
    ],
    gates=[
      GateSpec("g_range", "p1", "range", {"x_min": 400.0, "x_max": 900.0}, ["PopRange"]),
      GateSpec("g_split", "p1", "splitter", {"splitters": [300.0]}, ["PopSmall", "PopLarge"]),
      GateSpec("g_quad", "p2", "quadrant", {"x": 450.0, "y": 100.0}, ["UL", "UR", "LL", "LR"]),
      GateSpec("g_rect", "p2", "rectangle", {"x_min": 450.0, "x_max": 850.0, "y_min": 140.0, "y_max": 200.0}, ["PopRect"]),
      GateSpec("g_ell", "p3", "ellipse", {"x_min": 450.0, "x_max": 850.0, "y_min": 140.0, "y_max": 200.0}, ["PopEll"]),
      GateSpec("g_poly", "p3", "polygon", {"vertices": [(400, 120), (900, 120), (900, 220), (400, 220)]}, ["PopPoly"]),
    ],
    populations={
      "ALL": PopulationSpec("ALL", "ALL", "None", assigned_classes=["Total"]),
      "PopRange": PopulationSpec("PopRange", "PopRange", "p1", assigned_classes=["Class 1"]),
      "PopSmall": PopulationSpec("PopSmall", "PopSmall", "p1"),
      "PopLarge": PopulationSpec("PopLarge", "PopLarge", "p1"),
      "UL": PopulationSpec("UL", "UL", "p2"),
      "UR": PopulationSpec("UR", "UR", "p2", assigned_classes=["Class 2"]),
      "LL": PopulationSpec("LL", "LL", "p2"),
      "LR": PopulationSpec("LR", "LR", "p2"),
      "PopRect": PopulationSpec("PopRect", "PopRect", "p2"),
      "PopEll": PopulationSpec("PopEll", "PopEll", "p3"),
      "PopPoly": PopulationSpec("PopPoly", "PopPoly", "p3"),
      "Combo": PopulationSpec("Combo", "Combo", "PopRange AND NOT UR", is_logical=True, logical_expression="PopRange AND NOT UR", assigned_classes=["Class 3"]),
    },
  )

  pop_sets, class_sets, metrics = evaluate_classification(cs, objects)
  assert pop_sets["PopRange"] == {1, 2}
  assert pop_sets["PopSmall"] == {0}
  assert pop_sets["PopLarge"] == {1, 2, 3}
  assert pop_sets["UR"] == {1, 2}
  assert pop_sets["LR"] == {3}
  assert pop_sets["PopRect"] == {1, 2}
  assert pop_sets["PopEll"] == {1, 2}
  assert pop_sets["PopPoly"] == {1, 2}
  assert pop_sets["Combo"] == set()
  assert metrics["Class 1 Count"] == 2
  stats = population_statistics(objects, pop_sets["PopRange"])
  assert len(stats) >= 3


def test_growth_tracking_4pl_and_exports(tmp_path):
  t0 = datetime(2026, 1, 1, 9, 0, 0)
  hours = np.array([0.0, 24.0, 48.0, 72.0, 96.0, 120.0])
  y_true = four_param_logistic(hours, a=1200.0, b=2.5, c=60.0, d=18000.0)
  ts = [(t0 + timedelta(hours=float(h))).isoformat() for h in hours]
  fit = fit_growth_curve(ts, y_true.tolist())
  assert fit.r_squared > 0.99

  prof = PLATE_PROFILE_BY_NAME["96-Well Nexcelom3D ULA-96U Plate"]
  well_metrics = {"B2": {"Well Location": "B2", "Total Count": 1, "Confluence (%)": 22.5, "Mean Area (um^2)": 12400.0}}
  well_objs = {"B2": [{"Object ID": 1, "X Position (um)": 12.0, "Y Position (um)": -8.0, "Area (um^2)": 12400.0, "Smoothness": 0.92}]}
  well_imgs = {"B2": {"Brightfield": np.full((64, 64), 120, dtype=np.uint8)}}

  p_tab = export_well_level_csv(well_metrics, prof, tmp_path / "tab.csv", layout="Tabular (*.csv)")
  p_plate = export_well_level_csv(well_metrics, prof, tmp_path / "plate.csv", layout="Plate based (*.csv)")
  p_obj = export_object_level_csv(well_objs, prof, tmp_path / "obj.csv")
  p_fcs = export_object_level_fcs(well_objs, prof, tmp_path / "obj.fcs")
  p_ice = export_ice_or_acs(well_objs, well_imgs, prof, tmp_path / "exp.ice", include_images=True, compress_acs=False)
  p_acs = export_ice_or_acs(well_objs, well_imgs, prof, tmp_path / "exp.acs", include_images=True, compress_acs=True)
  p_tif = export_image_array(well_imgs["B2"]["Brightfield"], tmp_path / "w", image_format="TIFF")

  assert "B2" in p_tab.read_text()
  assert "Total Count" in p_plate.read_text()
  assert "Smoothness" in p_obj.read_text()

  fcs_bytes = p_fcs.read_bytes()
  assert fcs_bytes.startswith(b"FCS3.1")
  assert b"$CYT|Celigo Image Cytometer" in fcs_bytes

  ET.fromstring(p_ice.read_text())
  with zipfile.ZipFile(p_acs) as zf:
    names = zf.namelist()
    assert any(n.endswith(".ice") for n in names)
    assert any(n.endswith(".fcs") for n in names)
    assert any(n.endswith(".tif") for n in names)
  assert p_tif.exists()

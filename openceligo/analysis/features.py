"""Object-level (AOI) and well-level feature extraction matching Celigo Table 4 + Organoid metrics."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
from skimage import measure, morphology

from openceligo.analysis.segmentation import SegmentationOutput, segment_channel
from openceligo.analysis.well_mask import build_well_mask
from openceligo.core.models import AnalysisSettings, IdentificationSettings, PreFilteringSettings
from openceligo.core.plate_profiles import PlateProfile


@dataclass
class WellAnalysisResult:
  well_name: str
  metrics: Dict[str, Any]
  objects: List[Dict[str, Any]]
  label_mask: np.ndarray
  well_mask: np.ndarray
  intermediates_by_channel: Dict[str, SegmentationOutput]


def _convex_perimeter(binary_patch: np.ndarray) -> float:
  """Approximate convex hull perimeter in pixels from convex image boundary."""
  hull = morphology.convex_hull_image(binary_patch)
  return float(measure.perimeter(hull, neighborhood=8))


def extract_objects_and_filter(
  labels: np.ndarray,
  images_by_channel: Dict[str, np.ndarray],
  primary_channel: str,
  prefilter: PreFilteringSettings,
  microns_per_pixel: float = 1.0,
  core_mask: Optional[np.ndarray] = None,
) -> Tuple[List[Dict[str, Any]], np.ndarray]:
  """Extract Table 4 Celigo AOI features + Organoid descriptors and apply Pre-Filtering."""
  h, w = labels.shape[:2]
  cx_img, cy_img = w / 2.0, h / 2.0
  px_area_um2 = microns_per_pixel * microns_per_pixel

  # Vectorized pre-prune of sub-minimum-area noise labels BEFORE slow regionprops Python objects
  min_px = max(1, int(math.floor(prefilter.min_area_um2 / max(1e-6, px_area_um2))))
  max_px = int(math.ceil(prefilter.max_area_um2 / max(1e-6, px_area_um2)))
  if np.any(labels):
    counts = np.bincount(labels.ravel())
    keep = (counts >= min_px) & (counts <= max_px)
    keep[0] = False
    pruned_labels = np.where(keep[labels], labels, 0).astype(np.int32)
  else:
    pruned_labels = labels

  primary_img = images_by_channel[primary_channel]
  props = measure.regionprops(pruned_labels, intensity_image=primary_img)

  # Precompute per-channel intensity lookups cleanly
  other_channels = {k: v for k, v in images_by_channel.items()}
  filtered_labels = np.zeros_like(labels, dtype=np.int32)
  objects: List[Dict[str, Any]] = []
  new_id = 1

  for prop in props:
    area_um2 = float(prop.area) * px_area_um2
    mean_int = float(prop.intensity_mean)
    maj_px = float(prop.axis_major_length)
    min_px = float(prop.axis_minor_length)
    aspect_ratio = (min_px / maj_px) if maj_px > 1e-6 else 1.0

    # Pre-Filtering (Section 7.7.3)
    if not (prefilter.min_area_um2 <= area_um2 <= prefilter.max_area_um2):
      continue
    if not (prefilter.min_intensity <= mean_int <= prefilter.max_intensity):
      continue
    if aspect_ratio < prefilter.min_aspect_ratio:
      continue

    perim_px = max(1.0, float(prop.perimeter))
    perim_um = perim_px * microns_per_pixel
    form_factor = float(min(1.0, max(0.0, (4.0 * math.pi * float(prop.area)) / (perim_px * perim_px))))

    # Smoothness = convex_perimeter / true_perimeter (Table 4 p. 83)
    try:
      conv_p = _convex_perimeter(prop.image)
      smoothness = float(min(1.0, max(0.0, conv_p / perim_px)))
    except Exception:
      smoothness = float(min(1.0, max(0.0, prop.solidity)))

    if form_factor < prefilter.min_form_factor or smoothness < prefilter.min_smoothness:
      continue

    cy_obj, cx_obj = prop.centroid
    x_pos_um = (float(cx_obj) - cx_img) * microns_per_pixel
    y_pos_um = (float(cy_obj) - cy_img) * microns_per_pixel
    eq_diam_um = 2.0 * math.sqrt(area_um2 / math.pi)
    long_axis_um = maj_px * microns_per_pixel
    short_axis_um = min_px * microns_per_pixel

    # Core & Invasion/Halo metrics for 3D organoids and spheroid invasion assays
    dark_core_frac = 0.0
    core_area_um2 = 0.0
    invasion_area_um2 = 0.0
    invasion_index = 0.0
    if core_mask is not None:
      minr, minc, maxr, maxc = prop.bbox
      patch_core = core_mask[minr:maxr, minc:maxc] & prop.image
      core_px = float(np.sum(patch_core))
      dark_core_frac = core_px / max(1.0, float(prop.area))
      core_area_um2 = core_px * px_area_um2
      invasion_area_um2 = max(0.0, area_um2 - core_area_um2)
      invasion_index = invasion_area_um2 / max(1.0, core_area_um2) if core_area_um2 > 0 else 0.0

    # Multi-channel intensities within the AOI mask
    minr, minc, maxr, maxc = prop.bbox
    obj_mask_local = prop.image
    rec: Dict[str, Any] = {
      "Object ID": new_id,
      "X Position (um)": round(x_pos_um, 2),
      "Y Position (um)": round(y_pos_um, 2),
      "Area (um^2)": round(area_um2, 2),
      "Diameter (um)": round(eq_diam_um, 2),
      "Long Axis Diameter (um)": round(long_axis_um, 2),
      "Short Axis Diameter (um)": round(short_axis_um, 2),
      "Perimeter (um)": round(perim_um, 2),
      "Form Factor": round(form_factor, 4),
      "Smoothness": round(smoothness, 4),
      "Aspect Ratio": round(aspect_ratio, 4),
      "Solidity": round(float(prop.solidity), 4),
      "Dark Core Fraction": round(dark_core_frac, 4),
      "Core Area (um^2)": round(core_area_um2, 2),
      "Invasion/Halo Area (um^2)": round(invasion_area_um2, 2),
      "Invasion Index": round(invasion_index, 4),
      "Mean Intensity": round(mean_int, 2),
      "Integrated Intensity": round(float(np.sum(prop.image_intensity)), 1),
      "BBox": [int(minr), int(minc), int(maxr), int(maxc)],
    }

    for ch_name, ch_img in other_channels.items():
      vals = ch_img[minr:maxr, minc:maxc][obj_mask_local]
      rec[f"{ch_name}: Mean Intensity"] = round(float(np.mean(vals)), 2) if vals.size else 0.0
      rec[f"{ch_name}: Integrated Intensity"] = round(float(np.sum(vals)), 1) if vals.size else 0.0

    # Viability / colocalization helpers when Green/Red or Live/Dead channels are present
    filtered_labels[minr:maxr, minc:maxc][obj_mask_local] = new_id
    objects.append(rec)
    new_id += 1

  return objects, filtered_labels


def analyze_well(
  well_name: str,
  images_by_channel: Dict[str, np.ndarray],
  analysis_settings: AnalysisSettings,
  plate_profile: PlateProfile,
  microns_per_pixel: float = 1.0,
) -> WellAnalysisResult:
  """Run full Celigo Identification + Pre-Filtering + Multi-Channel summary for one well."""
  if not images_by_channel:
    raise ValueError("images_by_channel must not be empty")

  channel_names = list(images_by_channel.keys())
  ref_img = images_by_channel[channel_names[0]]
  expected_r_px = (plate_profile.well_diameter_mm * 1000.0 / 2.0) / max(0.1, microns_per_pixel)
  well_mask, _ = build_well_mask(
    ref_img,
    well_mask_enabled=analysis_settings.well_mask_enabled,
    mode=analysis_settings.well_mask_mode,
    percent_well_mask=analysis_settings.well_mask_percent,
    expected_radius_px=expected_r_px,
  )

  intermediates: Dict[str, SegmentationOutput] = {}
  for ch_name, img in images_by_channel.items():
    id_cfg = analysis_settings.identification_by_channel.get(
      ch_name,
      IdentificationSettings(
        channel_name=ch_name,
        algorithm="Fluorescence" if "brightfield" not in ch_name.lower() and "mask" not in ch_name.lower() else "Organoid Multi-Zone",
      ),
    )
    intermediates[ch_name] = segment_channel(img, well_mask, id_cfg, microns_per_pixel=microns_per_pixel)

  # Primary segmentation channel: prefer Mask/Brightfield if available, else first channel
  primary_ch = next(
    (c for c in channel_names if "mask" in c.lower() or "brightfield" in c.lower() or "cells" in c.lower()),
    channel_names[0],
  )
  primary_seg = intermediates[primary_ch]
  pf_cfg = analysis_settings.prefiltering_by_feature.get(
    primary_ch,
    next(iter(analysis_settings.prefiltering_by_feature.values()), PreFilteringSettings(feature_type=primary_ch)),
  )

  objects, filtered_labels = extract_objects_and_filter(
    primary_seg.labels,
    images_by_channel,
    primary_ch,
    pf_cfg,
    microns_per_pixel=microns_per_pixel,
    core_mask=primary_seg.core_mask,
  )

  # Mark per-channel positivity on each primary object
  for ch_name in channel_names:
    if ch_name == primary_ch:
      continue
    ch_mask = intermediates[ch_name].binary_mask
    for obj in objects:
      r0, c0, r1, c1 = obj["BBox"]
      oid = obj["Object ID"]
      patch_obj = filtered_labels[r0:r1, c0:c1] == oid
      patch_ch = ch_mask[r0:r1, c0:c1]
      overlap = float(np.sum(patch_obj & patch_ch)) / max(1.0, float(np.sum(patch_obj)))
      obj[f"{ch_name}: Positive"] = overlap >= 0.15

  well_mask_area_px = max(1, int(np.sum(well_mask)))
  well_mask_area_um2 = well_mask_area_px * microns_per_pixel * microns_per_pixel
  obj_area_px = int(np.sum(filtered_labels > 0))
  confluence_pct = (obj_area_px / well_mask_area_px) * 100.0
  well_sampled_pct = min(100.0, (well_mask_area_um2 / max(1.0, plate_profile.well_area_mm2 * 1e6)) * 100.0)
  total_count = len(objects)

  conc_cells_ml: Any = "NaN"
  if analysis_settings.compute_concentration and analysis_settings.sample_volume_ul > 0 and well_sampled_pct > 0:
    conc_cells_ml = round((total_count / (well_sampled_pct / 100.0)) / (analysis_settings.sample_volume_ul / 1000.0), 1)

  areas = [o["Area (um^2)"] for o in objects]
  diams = [o["Diameter (um)"] for o in objects]
  forms = [o["Form Factor"] for o in objects]
  smooths = [o["Smoothness"] for o in objects]
  cores = [o["Dark Core Fraction"] for o in objects]
  core_areas = [o["Core Area (um^2)"] for o in objects]
  inv_areas = [o["Invasion/Halo Area (um^2)"] for o in objects]
  inv_idxs = [o["Invasion Index"] for o in objects]

  metrics: Dict[str, Any] = {
    "Well Location": well_name,
    "Total Count": total_count,
    "Confluence (%)": round(confluence_pct, 2),
    "Total Area (um^2)": round(float(sum(areas)), 2),
    "Well Mask Area (um^2)": round(well_mask_area_um2, 1),
    "Well Sampled (%)": round(well_sampled_pct, 2),
    "Concentration (cells/mL)": conc_cells_ml,
    "Mean Area (um^2)": round(float(np.mean(areas)), 2) if areas else 0.0,
    "SD Area (um^2)": round(float(np.std(areas)), 2) if areas else 0.0,
    "Mean Diameter (um)": round(float(np.mean(diams)), 2) if diams else 0.0,
    "Mean Form Factor": round(float(np.mean(forms)), 4) if forms else 0.0,
    "Mean Smoothness": round(float(np.mean(smooths)), 4) if smooths else 0.0,
    "Mean Dark Core Fraction": round(float(np.mean(cores)), 4) if cores else 0.0,
    "Mean Core Area (um^2)": round(float(np.mean(core_areas)), 2) if core_areas else 0.0,
    "Mean Invasion Area (um^2)": round(float(np.mean(inv_areas)), 2) if inv_areas else 0.0,
    "Mean Invasion Index": round(float(np.mean(inv_idxs)), 4) if inv_idxs else 0.0,
  }

  for ch_name in channel_names:
    vals = [o.get(f"{ch_name}: Mean Intensity", 0.0) for o in objects]
    metrics[f"AVG {ch_name} Mean Intensity"] = round(float(np.mean(vals)), 2) if vals else 0.0
    if ch_name != primary_ch:
      pos_cnt = sum(1 for o in objects if o.get(f"{ch_name}: Positive", False))
      metrics[f"{ch_name} Count"] = pos_cnt
      metrics[f"% {ch_name}"] = round((pos_cnt / total_count * 100.0) if total_count else 0.0, 2)

  return WellAnalysisResult(
    well_name=well_name,
    metrics=metrics,
    objects=objects,
    label_mask=filtered_labels,
    well_mask=well_mask,
    intermediates_by_channel=intermediates,
  )

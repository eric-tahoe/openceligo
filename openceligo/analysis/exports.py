"""Complete Celigo export suite: Plate/Tabular CSV, binary FCS 3.1, ICE/ACS, and TIFF/PNG/JPEG/BMP."""

from __future__ import annotations

import csv
import io
import math
import struct
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import numpy as np
from PIL import Image
import tifffile

from openceligo.core.models import ExportOptions
from openceligo.core.plate_profiles import PlateProfile


def export_well_level_csv(
  well_metrics: Dict[str, Dict[str, Any]],
  profile: PlateProfile,
  output_path: Path | str,
  layout: str = "Plate based (*.csv)",
) -> Path:
  """Export well-level data in Celigo Plate-based grid CSV or Tabular row CSV (Section 9.7.2.2)."""
  out = Path(output_path)
  out.parent.mkdir(parents=True, exist_ok=True)
  if not well_metrics:
    out.write_text("")
    return out

  sample_m = next(iter(well_metrics.values()))
  metric_keys = [k for k in sample_m.keys() if k != "Well Location"]

  with out.open("w", newline="", encoding="utf-8") as f:
    writer = csv.writer(f)
    if "Tabular" in layout:
      writer.writerow(["Well", "Row", "Column"] + metric_keys)
      for wname in sorted(well_metrics.keys()):
        r, c = profile.parse_well_name(wname)
        m = well_metrics[wname]
        writer.writerow([wname, chr(ord("A") + r), c + 1] + [m.get(k, "") for k in metric_keys])
    else:
      # Plate-based layout: one grid per measurement
      for k in metric_keys:
        writer.writerow([k])
        writer.writerow([""] + [str(c + 1) for c in range(profile.cols)])
        for r in range(profile.rows):
          row_vals = [profile.well_name(r, c) for c in range(profile.cols)]
          cells = [well_metrics.get(wn, {}).get(k, "") for wn in row_vals]
          writer.writerow([chr(ord("A") + r)] + cells)
        writer.writerow([])
  return out


def export_object_level_csv(
  well_objects: Dict[str, List[Dict[str, Any]]],
  profile: PlateProfile,
  output_path: Path | str,
) -> Path:
  """Export collated object-level data CSV (Section 9.7.1.1 & 9.7.2.2)."""
  out = Path(output_path)
  out.parent.mkdir(parents=True, exist_ok=True)
  rows: List[Dict[str, Any]] = []
  for wname in sorted(well_objects.keys()):
    r, c = profile.parse_well_name(wname)
    for obj in well_objects[wname]:
      item = {"Well": wname, "Row": chr(ord("A") + r), "Column": c + 1}
      for k, v in obj.items():
        if k != "BBox":
          item[k] = v
      rows.append(item)

  with out.open("w", newline="", encoding="utf-8") as f:
    if not rows:
      f.write("Well,Row,Column\n")
      return out
    headers = list(rows[0].keys())
    writer = csv.DictWriter(f, fieldnames=headers)
    writer.writeheader()
    writer.writerows(rows)
  return out


def export_object_level_fcs(
  well_objects: Dict[str, List[Dict[str, Any]]],
  profile: PlateProfile,
  output_path: Path | str,
  plate_id: str = "OpenCeligoPlate",
) -> Path:
  """Write a genuine ISAC FCS 3.1 binary file compatible with FlowJo, FCS Express, and FlowKit."""
  out = Path(output_path)
  out.parent.mkdir(parents=True, exist_ok=True)

  flat_rows: List[Tuple[str, int, int, Dict[str, Any]]] = []
  for wname in sorted(well_objects.keys()):
    r, c = profile.parse_well_name(wname)
    for obj in well_objects[wname]:
      flat_rows.append((wname, r + 1, c + 1, obj))

  numeric_cols: List[str] = []
  if flat_rows:
    sample = flat_rows[0][3]
    numeric_cols = [
      k for k, v in sample.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]

  param_names = ["Row", "Column"] + numeric_cols
  if flat_rows:
    data = np.zeros((len(flat_rows), len(param_names)), dtype=np.float32)
    for idx, (_, row_num, col_num, obj) in enumerate(flat_rows):
      data[idx, 0] = float(row_num)
      data[idx, 1] = float(col_num)
      for p_i, col_name in enumerate(numeric_cols, start=2):
        data[idx, p_i] = float(obj.get(col_name, 0.0))
  else:
    data = np.zeros((0, len(param_names)), dtype=np.float32)

  text_pairs: Dict[str, str] = {
    "$BEGINANALYSIS": "0",
    "$ENDANALYSIS": "0",
    "$BEGINSTEXT": "0",
    "$ENDSTEXT": "0",
    "$BYTEORD": "1,2,3,4",
    "$DATATYPE": "F",
    "$MODE": "L",
    "$NEXTDATA": "0",
    "$PAR": str(len(param_names)),
    "$TOT": str(len(flat_rows)),
    "$CYT": "Celigo Image Cytometer (OpenCeligo)",
    "$SMNO": plate_id,
  }
  for idx, pname in enumerate(param_names, start=1):
    col_max = float(np.max(data[:, idx - 1])) if data.shape[0] > 0 else 1000.0
    rng = max(1.0, col_max * 1.1)
    text_pairs[f"$P{idx}N"] = pname
    text_pairs[f"$P{idx}S"] = pname
    text_pairs[f"$P{idx}B"] = "32"
    text_pairs[f"$P{idx}E"] = "0,0"
    text_pairs[f"$P{idx}R"] = f"{int(math.ceil(rng))}"

  # Build pipe-delimited TEXT segment (first pass to compute exact offsets)
  delim = "|"
  raw_text = delim + delim.join(f"{k}{delim}{v}" for k, v in text_pairs.items()) + delim
  text_bytes = raw_text.encode("utf-8")

  header_len = 58
  text_start = 256
  text_end = text_start + len(text_bytes) - 1
  data_start = ((text_end + 1 + 255) // 256) * 256
  data_bytes = data.astype("<f4").tobytes()
  data_end = data_start + max(0, len(data_bytes) - 1) if len(data_bytes) else data_start

  # Update $BEGINDATA / $ENDDATA inside TEXT
  text_pairs["$BEGINDATA"] = str(data_start)
  text_pairs["$ENDDATA"] = str(data_end)
  raw_text = delim + delim.join(f"{k}{delim}{v}" for k, v in text_pairs.items()) + delim
  text_bytes = raw_text.encode("utf-8")
  text_end = text_start + len(text_bytes) - 1
  data_start = ((text_end + 1 + 255) // 256) * 256
  data_end = data_start + max(0, len(data_bytes) - 1) if len(data_bytes) else data_start

  header = (
    f"FCS3.1    "
    f"{text_start:>8d}"
    f"{text_end:>8d}"
    f"{data_start:>8d}"
    f"{data_end:>8d}"
    f"{0:>8d}"
    f"{0:>8d}"
  ).encode("ascii")
  assert len(header) == header_len

  buf = bytearray(data_start + len(data_bytes))
  buf[0:header_len] = header
  buf[header_len:text_start] = b" " * (text_start - header_len)
  buf[text_start : text_start + len(text_bytes)] = text_bytes
  buf[text_start + len(text_bytes) : data_start] = b" " * (data_start - (text_start + len(text_bytes)))
  if data_bytes:
    buf[data_start : data_start + len(data_bytes)] = data_bytes
  out.write_bytes(bytes(buf))
  return out


def export_ice_or_acs(
  well_objects: Dict[str, List[Dict[str, Any]]],
  well_images: Dict[str, Dict[str, np.ndarray]],
  profile: PlateProfile,
  output_path: Path | str,
  include_images: bool = True,
  compress_acs: bool = False,
  plate_id: str = "OpenCeligoPlate",
) -> Path:
  """Export Image Cytometry Experiment (.ice) XML Data Directory or compressed .acs bundle."""
  out = Path(output_path)
  if compress_acs and out.suffix.lower() != ".acs":
    out = out.with_suffix(".acs")
  elif not compress_acs and out.suffix.lower() != ".ice":
    out = out.with_suffix(".ice")

  work_dir = out.parent / f"{out.stem}_ice_assets"
  work_dir.mkdir(parents=True, exist_ok=True)
  fcs_path = work_dir / f"{out.stem}.fcs"
  export_object_level_fcs(well_objects, profile, fcs_path, plate_id=plate_id)

  root = ET.Element("ImageCytometryExperiment", version="1.0", instrument="OpenCeligo")
  ET.SubElement(root, "FCSFile", href=fcs_path.name)
  wells_el = ET.SubElement(root, "Wells", plateProfile=profile.name, plateID=plate_id)
  asset_files = [fcs_path]

  for wname in sorted(well_objects.keys()):
    w_el = ET.SubElement(wells_el, "Well", location=wname, count=str(len(well_objects[wname])))
    if include_images and wname in well_images:
      for ch_name, arr in well_images[wname].items():
        img_file = work_dir / f"{wname}_{ch_name.replace(' ', '_')}.tif"
        tifffile.imwrite(img_file, arr, compression="zlib")
        asset_files.append(img_file)
        ET.SubElement(w_el, "Image", channel=ch_name, href=img_file.name, width=str(arr.shape[1]), height=str(arr.shape[0]))

  ice_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
  if compress_acs:
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
      zf.writestr(f"{out.stem}.ice", ice_bytes)
      for af in asset_files:
        zf.write(af, arcname=af.name)
  else:
    out.write_bytes(ice_bytes)
  return out


def export_image_array(
  image: np.ndarray,
  output_path: Path | str,
  image_format: str = "TIFF",
  downsample_factor: int = 1,
) -> Path:
  """Export grayscale or RGB composite image to TIFF, PNG, JPEG, or BMP."""
  out = Path(output_path)
  out.parent.mkdir(parents=True, exist_ok=True)
  arr = image
  if downsample_factor > 1:
    arr = arr[::downsample_factor, ::downsample_factor]
  fmt = image_format.upper()
  if fmt in ("TIF", "TIFF"):
    tifffile.imwrite(out.with_suffix(".tif"), arr, compression="zlib")
    return out.with_suffix(".tif")
  if arr.dtype == np.uint16:
    arr = (arr / 256).astype(np.uint8)
  pil_img = Image.fromarray(arr)
  if fmt in ("JPG", "JPEG"):
    if pil_img.mode != "RGB" and pil_img.mode != "L":
      pil_img = pil_img.convert("RGB")
    target = out.with_suffix(".jpg")
    pil_img.save(target, format="JPEG", quality=92)
    return target
  if fmt == "BMP":
    target = out.with_suffix(".bmp")
    pil_img.save(target, format="BMP")
    return target
  target = out.with_suffix(".png")
  pil_img.save(target, format="PNG")
  return target

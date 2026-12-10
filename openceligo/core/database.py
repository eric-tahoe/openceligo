"""SQLite + structured image/overlay storage replicating the Celigo v5.2 database."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
import xml.etree.ElementTree as ET
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
from PIL import Image
import tifffile

from openceligo.core.models import (
  AnalysisSettings,
  ClassificationSettings,
  ExperimentRecord,
  ExportOptions,
  ProjectRecord,
  ScanAcquisitionSettings,
  dataclass_from_dict,
)
from openceligo.core.plate_profiles import PLATE_PROFILE_BY_NAME, PlateProfile


def default_data_root() -> Path:
  env_dir = os.environ.get("OPENCELIGO_DATA_DIR")
  if env_dir:
    return Path(env_dir).expanduser()
  return Path.home() / ".openceligo"


class CeligoDatabase:
  """Persistent SQLite database + image/mask storage for OpenCeligo."""

  def __init__(self, root_dir: Optional[Path | str] = None) -> None:
    self.root_dir = Path(root_dir) if root_dir is not None else default_data_root()
    self.root_dir.mkdir(parents=True, exist_ok=True)
    self.images_dir = self.root_dir / "images"
    self.overlays_dir = self.root_dir / "overlays"
    self.exports_dir = self.root_dir / "exports"
    self.configs_dir = self.root_dir / "configs"
    for d in (self.images_dir, self.overlays_dir, self.exports_dir, self.configs_dir):
      d.mkdir(parents=True, exist_ok=True)
    self.db_path = self.root_dir / "openceligo.db"
    self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
    self._conn.row_factory = sqlite3.Row
    self._conn.execute("PRAGMA journal_mode = WAL;")
    self._conn.execute("PRAGMA synchronous = NORMAL;")
    self._conn.execute("PRAGMA foreign_keys = ON;")
    self._init_schema()
    self._seed_defaults()

  def close(self) -> None:
    self._conn.close()

  def _init_schema(self) -> None:
    cur = self._conn.cursor()
    cur.executescript(
      """
      CREATE TABLE IF NOT EXISTS users (
        login_id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'Admin'
      );

      CREATE TABLE IF NOT EXISTS preferences (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS custom_plate_profiles (
        name TEXT PRIMARY KEY,
        data_json TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS plates (
        id TEXT PRIMARY KEY,
        plate_id TEXT NOT NULL,
        plate_profile_name TEXT NOT NULL,
        folder TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(plate_id, plate_profile_name)
      );

      CREATE TABLE IF NOT EXISTS scans (
        id TEXT PRIMARY KEY,
        plate_db_id TEXT NOT NULL REFERENCES plates(id) ON DELETE CASCADE,
        scan_time TEXT NOT NULL,
        application_suite TEXT NOT NULL,
        application_name TEXT NOT NULL,
        channel_count INTEGER NOT NULL,
        image_format TEXT NOT NULL DEFAULT 'Compact',
        scanned_by TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        acquisition_settings_json TEXT NOT NULL,
        images_deleted INTEGER NOT NULL DEFAULT 0
      );

      CREATE TABLE IF NOT EXISTS well_images (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scan_id TEXT NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
        well_name TEXT NOT NULL,
        channel_index INTEGER NOT NULL,
        channel_name TEXT NOT NULL,
        fov_index INTEGER NOT NULL,
        file_path TEXT NOT NULL,
        width INTEGER NOT NULL,
        height INTEGER NOT NULL,
        bit_depth INTEGER NOT NULL DEFAULT 8,
        microns_per_pixel REAL NOT NULL DEFAULT 1.0,
        z_mm REAL NOT NULL DEFAULT 0.0,
        exposure_us INTEGER NOT NULL DEFAULT 1000,
        gain REAL NOT NULL DEFAULT 1.0,
        stage_x_mm REAL NOT NULL DEFAULT 0.0,
        stage_y_mm REAL NOT NULL DEFAULT 0.0,
        UNIQUE(scan_id, well_name, channel_index, fov_index)
      );

      CREATE TABLE IF NOT EXISTS scan_results (
        id TEXT PRIMARY KEY,
        scan_id TEXT NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
        result_time TEXT NOT NULL,
        application_suite TEXT NOT NULL,
        application_name TEXT NOT NULL,
        analyzed_by TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        analysis_settings_json TEXT NOT NULL,
        classification_settings_json TEXT NOT NULL,
        reported_on INTEGER NOT NULL DEFAULT 0
      );

      CREATE TABLE IF NOT EXISTS well_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        result_id TEXT NOT NULL REFERENCES scan_results(id) ON DELETE CASCADE,
        well_name TEXT NOT NULL,
        metrics_json TEXT NOT NULL,
        objects_json TEXT NOT NULL,
        overlay_path TEXT DEFAULT '',
        UNIQUE(result_id, well_name)
      );

      CREATE TABLE IF NOT EXISTS experiments (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        folder TEXT NOT NULL,
        plate_profile_name TEXT NOT NULL,
        data_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS analysis_settings_lib (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        folder TEXT NOT NULL,
        application_suite TEXT NOT NULL,
        application_name TEXT NOT NULL,
        data_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS classification_settings_lib (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        folder TEXT NOT NULL,
        application_suite TEXT NOT NULL,
        application_name TEXT NOT NULL,
        data_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        plate_profile_name TEXT NOT NULL,
        experiment_name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        export_options_json TEXT NOT NULL,
        skip_verification INTEGER NOT NULL DEFAULT 0,
        icon_path TEXT,
        last_used_at TEXT NOT NULL
      );
      """
    )
    self._conn.commit()

  def _seed_defaults(self) -> None:
    cur = self._conn.cursor()
    # User Guide 5.1: default login is Ladmin with blank password
    cur.execute(
      "INSERT OR IGNORE INTO users (login_id, display_name, password_hash, role) VALUES (?, ?, ?, ?)",
      ("Ladmin", "Local Administrator", "", "Admin"),
    )
    cur.execute(
      "INSERT OR IGNORE INTO users (login_id, display_name, password_hash, role) VALUES (?, ?, ?, ?)",
      ("Demo", "Demo User", "", "User"),
    )
    defaults = {
      "acquisition_mode": "Compact",
      "auto_search_data_management": "true",
      "self_test_pdf_on_startup": "false",
      "fcs_express_path": "",
      "default_export_folder": str(self.exports_dir),
    }
    for k, v in defaults.items():
      cur.execute("INSERT OR IGNORE INTO preferences (key, value) VALUES (?, ?)", (k, v))
    self._conn.commit()

  # -- Users & Preferences ---------------------------------------------------

  def authenticate(self, login_id: str, password: str = "") -> Optional[Dict[str, str]]:
    row = self._conn.execute(
      "SELECT login_id, display_name, password_hash, role FROM users WHERE LOWER(login_id) = LOWER(?)",
      (login_id.strip(),),
    ).fetchone()
    if row is None:
      return None
    if row["password_hash"] != "" and row["password_hash"] != password:
      return None
    return dict(row)

  def list_users(self) -> List[Dict[str, str]]:
    rows = self._conn.execute("SELECT login_id, display_name, role FROM users ORDER BY login_id").fetchall()
    return [dict(r) for r in rows]

  def create_user(self, login_id: str, display_name: str, password: str = "", role: str = "User") -> None:
    self._conn.execute(
      "INSERT OR REPLACE INTO users (login_id, display_name, password_hash, role) VALUES (?, ?, ?, ?)",
      (login_id.strip(), display_name.strip(), password, role),
    )
    self._conn.commit()

  def list_folders(self) -> List[str]:
    folders = {"Ladmin", "Demo"}
    for tbl in ("plates", "experiments", "analysis_settings_lib", "classification_settings_lib"):
      for row in self._conn.execute(f"SELECT DISTINCT folder FROM {tbl}").fetchall():
        if row[0]:
          folders.add(row[0])
    return sorted(folders)

  def get_preference(self, key: str, default: str = "") -> str:
    row = self._conn.execute("SELECT value FROM preferences WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default

  def set_preference(self, key: str, value: str) -> None:
    self._conn.execute("INSERT OR REPLACE INTO preferences (key, value) VALUES (?, ?)", (key, str(value)))
    self._conn.commit()

  # -- Plate Profiles --------------------------------------------------------

  def get_plate_profile(self, name: str) -> PlateProfile:
    if name in PLATE_PROFILE_BY_NAME:
      return PLATE_PROFILE_BY_NAME[name]
    row = self._conn.execute("SELECT data_json FROM custom_plate_profiles WHERE name = ?", (name,)).fetchone()
    if row:
      return PlateProfile(**json.loads(row["data_json"]))
    raise KeyError(f"Unknown plate profile: {name!r}")

  def save_custom_plate_profile(self, profile: PlateProfile) -> None:
    self._conn.execute(
      "INSERT OR REPLACE INTO custom_plate_profiles (name, data_json) VALUES (?, ?)",
      (profile.name, json.dumps(asdict(profile), indent=2)),
    )
    self._conn.commit()

  def list_custom_plate_profiles(self) -> List[PlateProfile]:
    rows = self._conn.execute("SELECT data_json FROM custom_plate_profiles ORDER BY name").fetchall()
    return [PlateProfile(**json.loads(r["data_json"])) for r in rows]

  # -- Plates, Scans, and Images ---------------------------------------------

  def get_or_create_plate(
    self,
    plate_id: str,
    plate_profile_name: str,
    folder: str = "Ladmin",
    description: str = "",
    created_by: str = "Ladmin",
  ) -> str:
    row = self._conn.execute(
      "SELECT id FROM plates WHERE plate_id = ? AND plate_profile_name = ?",
      (plate_id, plate_profile_name),
    ).fetchone()
    if row:
      if description:
        self._conn.execute("UPDATE plates SET description = ? WHERE id = ?", (description, row["id"]))
        self._conn.commit()
      return row["id"]
    uid = str(uuid.uuid4())
    self._conn.execute(
      "INSERT INTO plates (id, plate_id, plate_profile_name, folder, description, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
      (uid, plate_id, plate_profile_name, folder, description, created_by, datetime.now().isoformat(timespec="seconds")),
    )
    self._conn.commit()
    return uid

  def list_plates(self, folder: Optional[str] = None, search: str = "") -> List[Dict[str, Any]]:
    sql = """
      SELECT p.*, (SELECT COUNT(*) FROM scans s WHERE s.plate_db_id = p.id) AS scan_count
      FROM plates p WHERE 1=1
    """
    params: List[Any] = []
    if folder and folder != "All Folders":
      sql += " AND p.folder = ?"
      params.append(folder)
    if search:
      sql += " AND LOWER(p.plate_id) LIKE ?"
      params.append(f"%{search.lower()}%")
    sql += " ORDER BY p.plate_id COLLATE NOCASE"
    return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

  def update_plate_description(self, plate_db_id: str, description: str) -> None:
    self._conn.execute("UPDATE plates SET description = ? WHERE id = ?", (description, plate_db_id))
    self._conn.commit()

  def create_scan(
    self,
    plate_db_id: str,
    settings: ScanAcquisitionSettings,
    scanned_by: str = "Ladmin",
    description: str = "",
    image_format: str = "Compact",
    scan_time: Optional[str] = None,
  ) -> str:
    scan_id = str(uuid.uuid4())
    ts = scan_time or datetime.now().isoformat(timespec="seconds")
    self._conn.execute(
      """
      INSERT INTO scans (id, plate_db_id, scan_time, application_suite, application_name,
        channel_count, image_format, scanned_by, description, acquisition_settings_json)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
        scan_id,
        plate_db_id,
        ts,
        settings.application_suite,
        settings.application_name,
        len(settings.channels),
        image_format,
        scanned_by,
        description,
        json.dumps(asdict(settings)),
      ),
    )
    self._conn.commit()
    return scan_id

  def list_scans(
    self,
    plate_db_id: Optional[str] = None,
    plate_id_filter: str = "",
    plate_type_filter: str = "All",
    include_deleted_images: bool = True,
  ) -> List[Dict[str, Any]]:
    sql = """
      SELECT s.*, p.plate_id, p.plate_profile_name, p.folder,
        (SELECT COUNT(*) FROM scan_results r WHERE r.scan_id = s.id) AS result_count
      FROM scans s
      JOIN plates p ON p.id = s.plate_db_id
      WHERE 1=1
    """
    params: List[Any] = []
    if plate_db_id:
      sql += " AND s.plate_db_id = ?"
      params.append(plate_db_id)
    if plate_id_filter:
      sql += " AND LOWER(p.plate_id) LIKE ?"
      params.append(f"%{plate_id_filter.lower()}%")
    if plate_type_filter and plate_type_filter != "All":
      sql += " AND p.plate_profile_name = ?"
      params.append(plate_type_filter)
    if not include_deleted_images:
      sql += " AND s.images_deleted = 0"
    sql += " ORDER BY s.scan_time ASC"
    return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

  def get_scan(self, scan_id: str) -> Optional[Dict[str, Any]]:
    row = self._conn.execute(
      """
      SELECT s.*, p.plate_id, p.plate_profile_name, p.folder, p.description AS plate_description
      FROM scans s JOIN plates p ON p.id = s.plate_db_id WHERE s.id = ?
      """,
      (scan_id,),
    ).fetchone()
    return dict(row) if row else None

  def update_scan_description(self, scan_id: str, description: str) -> None:
    self._conn.execute("UPDATE scans SET description = ? WHERE id = ?", (description, scan_id))
    self._conn.commit()

  def delete_scan(self, scan_id: str) -> None:
    rows = self._conn.execute("SELECT file_path FROM well_images WHERE scan_id = ?", (scan_id,)).fetchall()
    for r in rows:
      p = Path(r["file_path"])
      if p.exists():
        p.unlink(missing_ok=True)
    self._conn.execute("DELETE FROM scans WHERE id = ?", (scan_id,))
    self._conn.commit()

  def delete_well_from_scan(self, scan_id: str, well_name: str) -> None:
    rows = self._conn.execute(
      "SELECT file_path FROM well_images WHERE scan_id = ? AND well_name = ?",
      (scan_id, well_name),
    ).fetchall()
    for r in rows:
      Path(r["file_path"]).unlink(missing_ok=True)
    self._conn.execute(
      "DELETE FROM well_images WHERE scan_id = ? AND well_name = ?",
      (scan_id, well_name),
    )
    self._conn.execute(
      "DELETE FROM well_results WHERE well_name = ? AND result_id IN (SELECT id FROM scan_results WHERE scan_id = ?)",
      (well_name, scan_id),
    )
    self._conn.commit()

  def save_well_image(
    self,
    scan_id: str,
    well_name: str,
    channel_index: int,
    channel_name: str,
    image: np.ndarray,
    fov_index: int = -1,
    microns_per_pixel: float = 1.0,
    z_mm: float = 0.0,
    exposure_us: int = 1000,
    gain: float = 1.0,
    stage_x_mm: float = 0.0,
    stage_y_mm: float = 0.0,
    compact: bool = True,
  ) -> Path:
    scan_dir = self.images_dir / scan_id / well_name
    scan_dir.mkdir(parents=True, exist_ok=True)
    tag = "stitched" if fov_index < 0 else f"fov{fov_index:02d}"
    ext = "png" if compact and image.dtype == np.uint8 else "tif"
    file_path = scan_dir / f"ch{channel_index}_{tag}.{ext}"
    if ext == "png":
      Image.fromarray(image).save(file_path, format="PNG", compress_level=1)
    else:
      tifffile.imwrite(file_path, image, compression="zlib" if compact else None)
    bit_depth = 16 if image.dtype == np.uint16 else 8
    h, w = image.shape[:2]
    self._conn.execute(
      """
      INSERT OR REPLACE INTO well_images
        (scan_id, well_name, channel_index, channel_name, fov_index, file_path,
         width, height, bit_depth, microns_per_pixel, z_mm, exposure_us, gain, stage_x_mm, stage_y_mm)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
        scan_id,
        well_name,
        channel_index,
        channel_name,
        fov_index,
        str(file_path),
        w,
        h,
        bit_depth,
        microns_per_pixel,
        z_mm,
        exposure_us,
        gain,
        stage_x_mm,
        stage_y_mm,
      ),
    )
    self._conn.commit()
    return file_path

  def load_well_image(
    self,
    scan_id: str,
    well_name: str,
    channel_index: int = 0,
    fov_index: int = -1,
  ) -> Optional[np.ndarray]:
    row = self._conn.execute(
      "SELECT file_path FROM well_images WHERE scan_id = ? AND well_name = ? AND channel_index = ? AND fov_index = ?",
      (scan_id, well_name, channel_index, fov_index),
    ).fetchone()
    if row is None:
      return None
    p = Path(row["file_path"])
    if not p.exists():
      return None
    if p.suffix.lower() in (".tif", ".tiff"):
      return tifffile.imread(p)
    return np.asarray(Image.open(p))

  def list_scan_wells(self, scan_id: str) -> List[str]:
    rows = self._conn.execute(
      "SELECT DISTINCT well_name FROM well_images WHERE scan_id = ? ORDER BY well_name",
      (scan_id,),
    ).fetchall()
    return [r["well_name"] for r in rows]

  def list_well_images_meta(self, scan_id: str, well_name: Optional[str] = None) -> List[Dict[str, Any]]:
    if well_name:
      rows = self._conn.execute(
        "SELECT * FROM well_images WHERE scan_id = ? AND well_name = ? ORDER BY channel_index, fov_index",
        (scan_id, well_name),
      ).fetchall()
    else:
      rows = self._conn.execute(
        "SELECT * FROM well_images WHERE scan_id = ? ORDER BY well_name, channel_index, fov_index",
        (scan_id,),
      ).fetchall()
    return [dict(r) for r in rows]

  # -- Scan Results & Well Results -------------------------------------------

  def create_scan_result(
    self,
    scan_id: str,
    application_suite: str,
    application_name: str,
    analysis_settings: AnalysisSettings,
    classification_settings: ClassificationSettings,
    analyzed_by: str = "Ladmin",
    description: str = "",
  ) -> str:
    result_id = str(uuid.uuid4())
    self._conn.execute(
      """
      INSERT INTO scan_results
        (id, scan_id, result_time, application_suite, application_name, analyzed_by, description,
         analysis_settings_json, classification_settings_json)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
        result_id,
        scan_id,
        datetime.now().isoformat(timespec="seconds"),
        application_suite,
        application_name,
        analyzed_by,
        description,
        json.dumps(asdict(analysis_settings)),
        json.dumps(asdict(classification_settings)),
      ),
    )
    self._conn.commit()
    return result_id

  def list_scan_results(self, scan_id: str) -> List[Dict[str, Any]]:
    rows = self._conn.execute(
      "SELECT * FROM scan_results WHERE scan_id = ? ORDER BY result_time DESC",
      (scan_id,),
    ).fetchall()
    return [dict(r) for r in rows]

  def get_scan_result(self, result_id: str) -> Optional[Dict[str, Any]]:
    row = self._conn.execute("SELECT * FROM scan_results WHERE id = ?", (result_id,)).fetchone()
    return dict(row) if row else None

  def update_scan_result_description(self, result_id: str, description: str) -> None:
    self._conn.execute("UPDATE scan_results SET description = ? WHERE id = ?", (description, result_id))
    self._conn.commit()

  def delete_scan_result(self, result_id: str) -> None:
    rows = self._conn.execute("SELECT overlay_path FROM well_results WHERE result_id = ?", (result_id,)).fetchall()
    for r in rows:
      if r["overlay_path"]:
        Path(r["overlay_path"]).unlink(missing_ok=True)
    self._conn.execute("DELETE FROM scan_results WHERE id = ?", (result_id,))
    self._conn.commit()

  def save_well_result(
    self,
    result_id: str,
    well_name: str,
    metrics: Dict[str, Any],
    objects: List[Dict[str, Any]],
    label_mask: Optional[np.ndarray] = None,
    well_mask: Optional[np.ndarray] = None,
  ) -> None:
    overlay_path = ""
    if label_mask is not None or well_mask is not None:
      out_dir = self.overlays_dir / result_id
      out_dir.mkdir(parents=True, exist_ok=True)
      p = out_dir / f"{well_name}.npz"
      arrays = {}
      if label_mask is not None:
        arrays["label_mask"] = label_mask.astype(np.int32)
      if well_mask is not None:
        arrays["well_mask"] = well_mask.astype(np.uint8)
      np.savez_compressed(p, **arrays)
      overlay_path = str(p)
    self._conn.execute(
      """
      INSERT OR REPLACE INTO well_results (result_id, well_name, metrics_json, objects_json, overlay_path)
      VALUES (?, ?, ?, ?, ?)
      """,
      (result_id, well_name, json.dumps(metrics), json.dumps(objects), overlay_path),
    )
    self._conn.commit()

  def load_well_result(self, result_id: str, well_name: str) -> Optional[Dict[str, Any]]:
    row = self._conn.execute(
      "SELECT * FROM well_results WHERE result_id = ? AND well_name = ?",
      (result_id, well_name),
    ).fetchone()
    if row is None:
      return None
    out = {
      "well_name": row["well_name"],
      "metrics": json.loads(row["metrics_json"]),
      "objects": json.loads(row["objects_json"]),
      "label_mask": None,
      "well_mask": None,
    }
    if row["overlay_path"] and Path(row["overlay_path"]).exists():
      npz = np.load(row["overlay_path"])
      if "label_mask" in npz:
        out["label_mask"] = npz["label_mask"]
      if "well_mask" in npz:
        out["well_mask"] = npz["well_mask"]
    return out

  def list_well_results(self, result_id: str) -> Dict[str, Dict[str, Any]]:
    rows = self._conn.execute(
      "SELECT well_name, metrics_json, objects_json FROM well_results WHERE result_id = ? ORDER BY well_name",
      (result_id,),
    ).fetchall()
    return {
      r["well_name"]: {
        "metrics": json.loads(r["metrics_json"]),
        "objects": json.loads(r["objects_json"]),
      }
      for r in rows
    }

  def mark_result_reported(self, result_id: str) -> None:
    self._conn.execute("UPDATE scan_results SET reported_on = 1 WHERE id = ?", (result_id,))
    self._conn.commit()

  # -- Experiments, Settings, Projects ---------------------------------------

  def save_experiment(self, record: ExperimentRecord) -> None:
    self._conn.execute(
      """
      INSERT OR REPLACE INTO experiments (id, name, folder, plate_profile_name, data_json, updated_at)
      VALUES (?, ?, ?, ?, ?, ?)
      """,
      (
        record.id,
        record.name,
        record.folder,
        record.plate_profile_name,
        record.to_json(),
        datetime.now().isoformat(timespec="seconds"),
      ),
    )
    self._conn.commit()

  def list_experiments(self, plate_profile_name: Optional[str] = None) -> List[ExperimentRecord]:
    rows = self._conn.execute("SELECT data_json FROM experiments ORDER BY name").fetchall()
    records: List[ExperimentRecord] = []
    for r in rows:
      d = json.loads(r["data_json"])
      rec = ExperimentRecord(
        id=d["id"],
        name=d["name"],
        folder=d["folder"],
        plate_profile_name=d["plate_profile_name"],
        scan_settings=dataclass_from_dict(ScanAcquisitionSettings, d["scan_settings"]),
        analysis_settings=dataclass_from_dict(AnalysisSettings, d["analysis_settings"]),
        classification_settings=dataclass_from_dict(ClassificationSettings, d["classification_settings"]),
      )
      if plate_profile_name:
        try:
          target_prof = self.get_plate_profile(plate_profile_name)
          exp_prof = self.get_plate_profile(rec.plate_profile_name)
          if (target_prof.rows, target_prof.cols) != (exp_prof.rows, exp_prof.cols):
            continue
        except KeyError:
          pass
      records.append(rec)
    return records

  def save_analysis_settings(
    self, name: str, folder: str, suite: str, app_name: str, settings: AnalysisSettings
  ) -> None:
    settings.name = name
    self._conn.execute(
      """
      INSERT OR REPLACE INTO analysis_settings_lib
        (id, name, folder, application_suite, application_name, data_json, updated_at)
      VALUES (COALESCE((SELECT id FROM analysis_settings_lib WHERE name = ?), ?), ?, ?, ?, ?, ?, ?)
      """,
      (
        name,
        str(uuid.uuid4()),
        name,
        folder,
        suite,
        app_name,
        json.dumps(asdict(settings)),
        datetime.now().isoformat(timespec="seconds"),
      ),
    )
    self._conn.commit()

  def list_analysis_settings(self) -> List[Dict[str, Any]]:
    rows = self._conn.execute("SELECT * FROM analysis_settings_lib ORDER BY name").fetchall()
    out = []
    for r in rows:
      d = dict(r)
      d["settings"] = dataclass_from_dict(AnalysisSettings, json.loads(r["data_json"]))
      out.append(d)
    return out

  def save_classification_settings(
    self, name: str, folder: str, suite: str, app_name: str, settings: ClassificationSettings
  ) -> None:
    settings.name = name
    self._conn.execute(
      """
      INSERT OR REPLACE INTO classification_settings_lib
        (id, name, folder, application_suite, application_name, data_json, updated_at)
      VALUES (COALESCE((SELECT id FROM classification_settings_lib WHERE name = ?), ?), ?, ?, ?, ?, ?, ?)
      """,
      (
        name,
        str(uuid.uuid4()),
        name,
        folder,
        suite,
        app_name,
        json.dumps(asdict(settings)),
        datetime.now().isoformat(timespec="seconds"),
      ),
    )
    self._conn.commit()

  def list_classification_settings(self) -> List[Dict[str, Any]]:
    rows = self._conn.execute("SELECT * FROM classification_settings_lib ORDER BY name").fetchall()
    out = []
    for r in rows:
      d = dict(r)
      d["settings"] = dataclass_from_dict(ClassificationSettings, json.loads(r["data_json"]))
      out.append(d)
    return out

  def save_project(self, project: ProjectRecord) -> None:
    self._conn.execute(
      """
      INSERT OR REPLACE INTO projects
        (id, name, plate_profile_name, experiment_name, description, export_options_json,
         skip_verification, icon_path, last_used_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
        project.id,
        project.name,
        project.plate_profile_name,
        project.experiment_name,
        project.description,
        json.dumps(asdict(project.export_options)),
        1 if project.skip_verification else 0,
        project.icon_path,
        datetime.now().isoformat(timespec="seconds"),
      ),
    )
    self._conn.commit()

  def list_projects(self) -> List[ProjectRecord]:
    rows = self._conn.execute("SELECT * FROM projects ORDER BY last_used_at DESC").fetchall()
    out: List[ProjectRecord] = []
    for r in rows:
      out.append(
        ProjectRecord(
          id=r["id"],
          name=r["name"],
          plate_profile_name=r["plate_profile_name"],
          experiment_name=r["experiment_name"],
          description=r["description"],
          export_options=ExportOptions(**json.loads(r["export_options_json"])),
          skip_verification=bool(r["skip_verification"]),
          icon_path=r["icon_path"],
        )
      )
    return out

  # -- XML Settings Export/Import (.cas / .ccs) ------------------------------

  @staticmethod
  def export_analysis_settings_xml(settings: AnalysisSettings, path: Path | str) -> Path:
    root = ET.Element("CeligoAnalysisSettings", version="5.2", name=settings.name)
    general = ET.SubElement(root, "General")
    for k, v in (
      ("WellMask", settings.well_mask_enabled),
      ("WellMaskUsageMode", settings.well_mask_mode),
      ("PercentWellMask", settings.well_mask_percent),
      ("CellConcentration", settings.compute_concentration),
      ("SampleVolumeUL", settings.sample_volume_ul),
      ("Merge", settings.merge_channels),
    ):
      ET.SubElement(general, k).text = str(v)
    ident = ET.SubElement(root, "Identification")
    for ch_name, id_cfg in settings.identification_by_channel.items():
      ch_el = ET.SubElement(ident, "Channel", name=ch_name)
      for k, v in asdict(id_cfg).items():
        ET.SubElement(ch_el, k).text = str(v)
    pf = ET.SubElement(root, "PreFiltering")
    for feat_name, pf_cfg in settings.prefiltering_by_feature.items():
      f_el = ET.SubElement(pf, "Feature", name=feat_name)
      for k, v in asdict(pf_cfg).items():
        ET.SubElement(f_el, k).text = str(v)
    out = Path(path)
    ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)
    return out

  @staticmethod
  def export_classification_settings_xml(settings: ClassificationSettings, path: Path | str) -> Path:
    root = ET.Element("CeligoClassificationSettings", version="5.2", name=settings.name)
    ET.SubElement(root, "JSONPayload").text = json.dumps(asdict(settings))
    out = Path(path)
    ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)
    return out

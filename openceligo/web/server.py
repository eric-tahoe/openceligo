"""HTTP server exposing the OpenCeligo light-mode web UI and REST API."""

from __future__ import annotations

import json
import mimetypes
import threading
import urllib.parse
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from openceligo.core.models import (
  AnalysisSettings,
  ChannelAcquisitionConfig,
  ClassificationSettings,
  ExperimentRecord,
  ExportOptions,
  ProjectRecord,
  ScanAcquisitionSettings,
  application_default_channels,
  dataclass_from_dict,
)
from openceligo.core.plate_profiles import PlateProfile
from openceligo.hardware.calibration import (
  calibrate_flat_field,
  calibrate_galvo_polynomial,
  calibrate_plate_alignment,
  calibrate_plate_focus_map,
  discover_attached_hardware,
)
from openceligo.hardware.config import CeligoConfig
from openceligo.web.session import CeligoWorkbenchSession

STATIC_DIR = Path(__file__).parent / "static"


class _Handler(BaseHTTPRequestHandler):
  session: CeligoWorkbenchSession

  def log_message(self, format: str, *args: Any) -> None:
    return

  def _send_json(self, payload: Any, status: int = 200) -> None:
    body = json.dumps(payload).encode("utf-8")
    self.send_response(status)
    self.send_header("Content-Type", "application/json; charset=utf-8")
    self.send_header("Content-Length", str(len(body)))
    self.send_header("Cache-Control", "no-store")
    self.end_headers()
    self.wfile.write(body)

  def _send_bytes(self, data: bytes, content_type: str, download_name: Optional[str] = None) -> None:
    self.send_response(200)
    self.send_header("Content-Type", content_type)
    self.send_header("Content-Length", str(len(data)))
    self.send_header("Cache-Control", "no-store")
    if download_name:
      self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
    self.end_headers()
    self.wfile.write(data)

  def _read_json(self) -> Dict[str, Any]:
    length = int(self.headers.get("Content-Length", "0") or "0")
    if length <= 0:
      return {}
    raw = self.rfile.read(length)
    return json.loads(raw.decode("utf-8"))

  def do_GET(self) -> None:
    parsed = urllib.parse.urlparse(self.path)
    path = parsed.path
    qs = urllib.parse.parse_qs(parsed.query)

    try:
      if path == "/" or path == "/index.html":
        html = (STATIC_DIR / "index.html").read_bytes()
        self._send_bytes(html, "text/html; charset=utf-8")
        return

      if path.startswith("/static/"):
        rel = path[len("/static/") :]
        target = (STATIC_DIR / rel).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
          self.send_error(HTTPStatus.NOT_FOUND)
          return
        ctype, _ = mimetypes.guess_type(str(target))
        self._send_bytes(target.read_bytes(), ctype or "application/octet-stream")
        return

      if path == "/api/state":
        self._send_json(self.session.state_snapshot())
        return

      if path == "/api/image/well.png":
        scan_id = qs.get("scan_id", [self.session.active_scan_id or ""])[0]
        well = qs.get("well", [self.session.active_well])[0]
        img_mode = qs.get("image_mode", ["Original Image"])[0]
        disp_mode = qs.get("display_mode", ["Outline Mode"])[0]
        show_obj = qs.get("show_objects", ["1"])[0] == "1"
        show_wm = qs.get("show_well_mask", ["0"])[0] == "1"
        max_dim = int(qs.get("max_dim", ["900"])[0])
        sel_oid = qs.get("selected_object_id", [None])[0]
        sel_oid_int = int(sel_oid) if sel_oid and sel_oid.isdigit() else None
        prefs_str = qs.get("channel_prefs", [None])[0]
        ch_prefs = json.loads(prefs_str) if prefs_str else None
        png = self.session.render_well_composite(
          scan_id,
          well,
          channel_prefs=ch_prefs,
          overlay_prefs={"show_objects": show_obj, "show_well_mask": show_wm, "display_mode": disp_mode},
          image_mode=img_mode,
          selected_object_id=sel_oid_int,
          max_dim=max_dim,
        )
        self._send_bytes(png, "image/png")
        return

      if path == "/api/db/plates":
        folder = qs.get("folder", [None])[0]
        search = qs.get("search", [""])[0]
        self._send_json({"plates": self.session.db.list_plates(folder=folder, search=search)})
        return

      if path == "/api/db/scans":
        pdb = qs.get("plate_db_id", [None])[0]
        pid_f = qs.get("plate_id", [""])[0]
        ptype_f = qs.get("plate_type", ["All"])[0]
        self._send_json(
          {
            "scans": self.session.db.list_scans(
              plate_db_id=pdb,
              plate_id_filter=pid_f,
              plate_type_filter=ptype_f,
              include_deleted_images=False,
            )
          }
        )
        return

      if path == "/api/db/scan_results":
        sid = qs.get("scan_id", [""])[0]
        self._send_json({"results": self.session.db.list_scan_results(sid)})
        return

      if path == "/api/db/experiments":
        prof = qs.get("plate_profile", [None])[0]
        exps = [asdict(e) for e in self.session.db.list_experiments(plate_profile_name=prof)]
        self._send_json({"experiments": exps})
        return

      if path == "/api/db/projects":
        projs = [asdict(p) for p in self.session.db.list_projects()]
        self._send_json({"projects": projs})
        return

      if path == "/api/db/settings":
        self._send_json(
          {
            "analysis": [
              {k: v for k, v in item.items() if k != "settings"}
              for item in self.session.db.list_analysis_settings()
            ],
            "classification": [
              {k: v for k, v in item.items() if k != "settings"}
              for item in self.session.db.list_classification_settings()
            ],
          }
        )
        return

      if path == "/api/gate/evaluate":
        w = qs.get("well", [self.session.active_well])[0]
        self._send_json(self.session.gate_evaluate_well(w))
        return

      if path == "/api/results/summary":
        rid = qs.get("result_id", [self.session.active_result_id or ""])[0]
        sid = qs.get("scan_id", [self.session.active_scan_id or ""])[0]
        wells_scanned = self.session.db.list_scan_wells(sid) if sid else []
        wr = self.session.db.list_well_results(rid) if rid else {}
        scan_meta = self.session.db.get_scan(sid) if sid else None
        res_meta = self.session.db.get_scan_result(rid) if rid else None
        self._send_json(
          {
            "scan": scan_meta,
            "result": res_meta,
            "wells_scanned": wells_scanned,
            "well_results": {w: v["metrics"] for w, v in wr.items()},
          }
        )
        return

      if path == "/api/calibration/discover":
        rep = discover_attached_hardware()
        self._send_json(
          {
            "ftdi_devices": [asdict(d) for d in rep.ftdi_devices],
            "cameras": [asdict(c) for c in rep.cameras],
            "notes": rep.notes,
            "config_calibration": asdict(self.session.config.calibration),
            "plate_focus_maps": list(self.session.config.plate_focus_maps.keys()),
          }
        )
        return

      if path == "/api/preferences":
        keys = ["acquisition_mode", "auto_search_data_management", "self_test_pdf_on_startup", "default_export_folder"]
        self._send_json({k: self.session.db.get_preference(k) for k in keys})
        return

      if path == "/api/export/download":
        fpath = Path(qs.get("path", [""])[0]).resolve()
        if not str(fpath).startswith(str(self.session.db.exports_dir.resolve())) or not fpath.is_file():
          self.send_error(HTTPStatus.NOT_FOUND)
          return
        ctype, _ = mimetypes.guess_type(str(fpath))
        self._send_bytes(fpath.read_bytes(), ctype or "application/octet-stream", download_name=fpath.name)
        return

      self.send_error(HTTPStatus.NOT_FOUND)
    except Exception as exc:
      self._send_json({"error": str(exc)}, status=500)

  def do_POST(self) -> None:
    parsed = urllib.parse.urlparse(self.path)
    path = parsed.path

    try:
      data = self._read_json()

      if path == "/api/login":
        user = self.session.db.authenticate(data.get("login_id", "Ladmin"), data.get("password", ""))
        if not user:
          self._send_json({"error": "Invalid Login ID or password"}, status=401)
          return
        self.session.current_user = user
        self._send_json({"user": user})
        return

      if path == "/api/logout":
        self.session.current_user = None
        self._send_json({"ok": True})
        return

      if path == "/api/demo/seed":
        res = self.session.seed_organoid_demo_timecourse()
        self._send_json(res)
        return

      if path == "/api/plate/load":
        res = self.session.load_plate(
          plate_id=data["plate_id"],
          profile_name=data["plate_profile_name"],
          folder=data.get("folder", "Ladmin"),
          plate_desc=data.get("plate_description", ""),
          scan_desc=data.get("scan_description", ""),
          experiment_name=data.get("experiment_name"),
        )
        self._send_json(res)
        return

      if path == "/api/plate/unload":
        self.session.runner.run(self.session.instrument.open_drawer())
        self._send_json({"ok": True})
        return

      if path == "/api/scan/settings":
        new_settings = dataclass_from_dict(ScanAcquisitionSettings, data)
        # If application changed and channels don't match, auto-update default channels
        if data.get("reset_channels_for_app"):
          names = application_default_channels(new_settings.application_suite, new_settings.application_name)
          new_settings.channels = [
            ChannelAcquisitionConfig(
              channel_name=n,
              illumination="Brightfield" if ("mask" in n.lower() or "bright" in n.lower() or "cells" in n.lower() or "confluence" in n.lower()) else ("Green 483/536" if idx == 0 else ("Red 531/629" if idx == 1 else "Blue 377/447")),
              acquisition_resolution_um=2 if new_settings.application_suite in ("Organoid AI", "Spheroid Analysis", "Tumorsphere", "Embryoid Body") else 1,
              exposure_us=1200 if ("mask" in n.lower() or "bright" in n.lower() or "cells" in n.lower()) else 45000,
            )
            for idx, n in enumerate(names)
          ]
        self.session.scan_settings = new_settings
        self._send_json({"scan_settings": asdict(new_settings)})
        return

      if path == "/api/scan/snap":
        well = data.get("well", self.session.active_well)
        ch_idx = int(data.get("channel_index", 0))
        fov_idx = data.get("fov_index")
        res = self.session.snap_live_view(well, channel_index=ch_idx, fov_index=fov_idx)
        self._send_json(res)
        return

      if path == "/api/scan/z":
        res = self.session.move_z_and_snap(
          delta_mm=data.get("delta_mm"),
          absolute_z_mm=data.get("absolute_z_mm"),
          channel_index=int(data.get("channel_index", 0)),
        )
        self._send_json(res)
        return

      if path == "/api/scan/autofocus":
        res = self.session.run_autofocus_action(
          channel_index=int(data.get("channel_index", 0)),
          register=bool(data.get("register", True)),
        )
        self._send_json(res)
        return

      if path == "/api/scan/autocalc":
        res = self.session.auto_calc_channel(channel_index=int(data.get("channel_index", 0)))
        self._send_json(res)
        return

      if path == "/api/scan/alignment":
        mode = data.get("mode", "Single Well")
        well = data.get("well", self.session.active_well)
        off, theta = self.session.runner.run(
          calibrate_plate_alignment(self.session.instrument, self.session.active_plate_profile, mode=mode, well_name=well)
        )
        self.session.instrument.plate_alignment_offset_mm = off
        self.session.instrument.plate_alignment_theta_rad = theta
        self._send_json({"offset_mm": list(off), "theta_rad": theta})
        return

      if path == "/api/scan/start":
        sid = self.session.start_scan(
          description=data.get("description", ""),
          simulated_day=float(data.get("simulated_day", 0.0)),
        )
        self._send_json({"scan_id": sid})
        return

      if path == "/api/scan/stop":
        self.session.instrument.abort_scan()
        self._send_json({"ok": True})
        return

      if path == "/api/scan/load_existing":
        res = self.session.load_existing_scan(data["scan_id"], result_id=data.get("result_id"))
        self._send_json(res)
        return

      if path == "/api/analyze/settings":
        self.session.analysis_settings = dataclass_from_dict(AnalysisSettings, data)
        self._send_json({"analysis_settings": asdict(self.session.analysis_settings)})
        return

      if path == "/api/analyze/preview":
        res = self.session.preview_well_analysis(well_name=data.get("well"))
        self._send_json(res)
        return

      if path == "/api/analyze/start":
        rid = self.session.start_full_analysis(description=data.get("description", ""))
        self._send_json({"result_id": rid})
        return

      if path == "/api/gate/settings":
        self.session.classification_settings = dataclass_from_dict(ClassificationSettings, data)
        ev = self.session.gate_evaluate_well(self.session.active_well)
        self._send_json(ev)
        return

      if path == "/api/presets/apply":
        res = self.session.apply_assay_preset(data["name"])
        self._send_json(res)
        return

      if path == "/api/analyze/pick_object":
        oid = self.session.pick_object_at_fraction(
          data.get("well", self.session.active_well),
          float(data["x_frac"]),
          float(data["y_frac"]),
        )
        self._send_json({"object_id": oid})
        return

      if path == "/api/analyze/export_xml":
        out = self.session.db.exports_dir / f"{self.session.analysis_settings.name.replace(' ', '_')}.cas"
        self.session.db.export_analysis_settings_xml(self.session.analysis_settings, out)
        self._send_json({"path": str(out)})
        return

      if path == "/api/gate/export_xml":
        out = self.session.db.exports_dir / f"{self.session.classification_settings.name.replace(' ', '_')}.ccs"
        self.session.db.export_classification_settings_xml(self.session.classification_settings, out)
        self._send_json({"path": str(out)})
        return

      if path == "/api/plate_profiles/save":
        prof = PlateProfile(**data)
        self.session.db.save_custom_plate_profile(prof)
        self._send_json({"ok": True, "profile": asdict(prof)})
        return

      if path == "/api/plate_profiles/setup_focus":
        res = self.session.setup_focus_for_plate_profile(data["name"])
        self._send_json(res)
        return

      if path == "/api/automation/toggle":
        self.session.automation_active = bool(data.get("active", not self.session.automation_active))
        self._send_json({"automation_active": self.session.automation_active})
        return

      if path == "/api/help/diagnostics":
        p = self.session.generate_diagnostic_bundle()
        self._send_json({"path": str(p)})
        return

      if path == "/api/db/save_experiment":
        rec = ExperimentRecord(
          name=data["name"],
          folder=data.get("folder", "Ladmin"),
          plate_profile_name=self.session.active_plate_profile.name,
          scan_settings=self.session.scan_settings,
          analysis_settings=self.session.analysis_settings,
          classification_settings=self.session.classification_settings,
        )
        self.session.db.save_experiment(rec)
        self.session.active_experiment_name = rec.name
        self._send_json({"ok": True, "name": rec.name})
        return

      if path == "/api/db/load_experiment":
        name = data["name"]
        for exp in self.session.db.list_experiments():
          if exp.name == name:
            self.session.scan_settings = exp.scan_settings
            self.session.analysis_settings = exp.analysis_settings
            self.session.classification_settings = exp.classification_settings
            self.session.active_experiment_name = exp.name
            self._send_json({"ok": True, "experiment": asdict(exp)})
            return
        self._send_json({"error": "Experiment not found"}, status=404)
        return

      if path == "/api/db/save_project":
        exp_name = data.get("experiment_name") or self.session.active_experiment_name
        # Ensure experiment exists in DB
        self.session.db.save_experiment(
          ExperimentRecord(
            name=exp_name,
            folder=data.get("folder", "Ladmin"),
            plate_profile_name=self.session.active_plate_profile.name,
            scan_settings=self.session.scan_settings,
            analysis_settings=self.session.analysis_settings,
            classification_settings=self.session.classification_settings,
          )
        )
        proj = ProjectRecord(
          name=data["name"],
          plate_profile_name=data.get("plate_profile_name", self.session.active_plate_profile.name),
          experiment_name=exp_name,
          description=data.get("description", ""),
          export_options=ExportOptions(**data.get("export_options", {})),
          skip_verification=bool(data.get("skip_verification", False)),
        )
        self.session.db.save_project(proj)
        self._send_json({"ok": True, "project": asdict(proj)})
        return

      if path == "/api/db/save_analysis_settings":
        self.session.db.save_analysis_settings(
          data["name"],
          data.get("folder", "Ladmin"),
          self.session.scan_settings.application_suite,
          self.session.scan_settings.application_name,
          self.session.analysis_settings,
        )
        self._send_json({"ok": True})
        return

      if path == "/api/db/save_classification_settings":
        self.session.db.save_classification_settings(
          data["name"],
          data.get("folder", "Ladmin"),
          self.session.scan_settings.application_suite,
          self.session.scan_settings.application_name,
          self.session.classification_settings,
        )
        self._send_json({"ok": True})
        return

      if path == "/api/db/delete_scan":
        self.session.db.delete_scan(data["scan_id"])
        if self.session.active_scan_id == data["scan_id"]:
          self.session.active_scan_id = None
          self.session.active_result_id = None
        self._send_json({"ok": True})
        return

      if path == "/api/db/delete_result":
        self.session.db.delete_scan_result(data["result_id"])
        if self.session.active_result_id == data["result_id"]:
          self.session.active_result_id = None
        self._send_json({"ok": True})
        return

      if path == "/api/db/delete_well":
        self.session.db.delete_well_from_scan(data["scan_id"], data["well_name"])
        self._send_json({"ok": True})
        return

      if path == "/api/db/update_description":
        kind = data["kind"]
        if kind == "plate":
          self.session.db.update_plate_description(data["id"], data["description"])
        elif kind == "scan":
          self.session.db.update_scan_description(data["id"], data["description"])
        elif kind == "result":
          self.session.db.update_scan_result_description(data["id"], data["description"])
        self._send_json({"ok": True})
        return

      if path == "/api/results/report_growth":
        rep = self.session.build_growth_tracking_report(
          scan_result_ids=data["result_ids"],
          metric_name=data.get("metric", "Mean Area (um^2)"),
          well_name=data.get("well_name"),
        )
        self._send_json(rep)
        return

      if path == "/api/export/bundle":
        rid = data.get("result_id") or self.session.active_result_id
        files = self.session.export_results_bundle(
          rid,
          export_well=bool(data.get("export_well", True)),
          well_format=data.get("well_format", "Tabular (*.csv)"),
          export_object=bool(data.get("export_object", False)),
          object_format=data.get("object_format", "CSV"),
          export_images=bool(data.get("export_images", False)),
          image_format=data.get("image_format", "TIFF"),
        )
        self._send_json({"files": files})
        return

      if path == "/api/batch/run":
        mode = data.get("mode", "export")  # "analysis" | "export"
        items = data.get("items", [])
        all_files: List[str] = []
        for item in items:
          sid = item["scan_id"]
          rid = item.get("result_id")
          if mode == "analysis":
            self.session.load_existing_scan(sid)
            if item.get("analysis_settings_name"):
              for aset in self.session.db.list_analysis_settings():
                if aset["name"] == item["analysis_settings_name"]:
                  self.session.analysis_settings = aset["settings"]
                  break
            rid = self.session.start_full_analysis(description="Batch Analysis")
            while self.session.analysis_progress["running"]:
              threading.Event().wait(0.05)
          if rid:
            files = self.session.export_results_bundle(
              rid,
              export_well=bool(item.get("well_export", True)),
              well_format=data.get("well_format", "Plate based (*.csv)"),
              export_object=bool(item.get("object_export", False)),
              object_format=data.get("object_format", "CSV"),
              export_images=bool(item.get("image_export", False)),
              image_format=data.get("image_format", "TIFF"),
            )
            all_files.extend(files)
        self._send_json({"files": all_files})
        return

      if path == "/api/calibration/run":
        step = data["step"]
        if step == "plate_alignment":
          off, theta = self.session.runner.run(
            calibrate_plate_alignment(
              self.session.instrument,
              self.session.active_plate_profile,
              mode=data.get("mode", "Four Wells"),
              well_name=self.session.active_well,
            )
          )
          self.session.config.calibration.calibrated_plate_corner_x += off[0]
          self.session.config.calibration.calibrated_plate_corner_y += off[1]
          self.session.config.calibration.calibrated_plate_to_stage_theta_radians += theta
          self.session.config.save_json(self.session.db.configs_dir / "celigo_config.json")
          self._send_json({"offset_mm": list(off), "theta_rad": theta})
          return

        if step == "flat_field":
          ch = data.get("channel", "brightfield")
          dark, gain_map = self.session.runner.run(calibrate_flat_field(self.session.instrument, channel=ch))
          self.session.instrument.flat_field_dark[ch] = dark
          self.session.instrument.flat_field_gain[ch] = gain_map
          self._send_json({"channel": ch, "gain_min": float(gain_map.min()), "gain_max": float(gain_map.max())})
          return

        if step == "galvo_polynomial":
          poly = self.session.runner.run(
            calibrate_galvo_polynomial(self.session.instrument, well_name=self.session.active_well)
          )
          for lf in (1, 2, 3, 4, 5):
            self.session.config.galvo_calibrations[lf] = poly
          self.session.config.save_json(self.session.db.configs_dir / "celigo_config.json")
          self._send_json({"order": poly.order, "linear_x": poly.forward.get("LinearXTerm")})
          return

        if step == "plate_focus_map":
          fmap = self.session.runner.run(
            calibrate_plate_focus_map(self.session.instrument, self.session.active_plate_profile)
          )
          self.session.config.save_json(self.session.db.configs_dir / "celigo_config.json")
          self._send_json({"plate_profile": fmap.plate_profile_name, "plane_coeffs": list(fmap.plane_coeffs)})
          return

        if step == "load_vendor_xml":
          cfg = CeligoConfig.from_install(data["config_root"])
          self.session.config = cfg
          self.session.instrument.config = cfg
          cfg.save_json(self.session.db.configs_dir / "celigo_config.json")
          self._send_json({"ok": True})
          return

        self._send_json({"error": f"Unknown calibration step {step!r}"}, status=400)
        return

      if path == "/api/preferences":
        for k, v in data.items():
          self.session.db.set_preference(k, str(v))
        self._send_json({"ok": True})
        return

      self.send_error(HTTPStatus.NOT_FOUND)
    except Exception as exc:
      self._send_json({"error": str(exc)}, status=500)


def start_server(
  session: CeligoWorkbenchSession,
  host: str = "127.0.0.1",
  port: int = 8765,
) -> ThreadingHTTPServer:
  class BoundHandler(_Handler):
    pass

  BoundHandler.session = session
  server = ThreadingHTTPServer((host, port), BoundHandler)
  threading.Thread(target=server.serve_forever, name="openceligo-http", daemon=True).start()
  return server

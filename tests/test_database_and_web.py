"""End-to-end tests for SQLite DB, Workbench Session, Organoid Demo Dataset, and HTTP REST API."""

import time
import urllib.request
import json

from openceligo.web.server import start_server
from openceligo.web.session import CeligoWorkbenchSession


def test_session_demo_and_http_api(tmp_path):
  session = CeligoWorkbenchSession(data_dir=tmp_path / "ocdata", use_simulator=True)
  server = start_server(session, host="127.0.0.1", port=0)
  port = server.server_address[1]
  base = f"http://127.0.0.1:{port}"

  try:
    def get_json(path):
      with urllib.request.urlopen(f"{base}{path}") as resp:
        return json.loads(resp.read().decode("utf-8"))

    def post_json(path, payload):
      req = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
      )
      with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))

    # 1. Seed 4-day organoid time-course
    seeded = post_json("/api/demo/seed", {})
    assert len(seeded["scan_ids"]) == 4
    assert len(seeded["result_ids"]) == 4

    # 2. Check HTML index & state
    with urllib.request.urlopen(f"{base}/") as resp:
      html = resp.read().decode("utf-8")
      assert "OpenCeligo" in html
    state = get_json("/api/state")
    assert state["instrument"]["mode"] == "Simulated"

    # 3. Preview analysis & gate evaluation
    prev = post_json("/api/analyze/preview", {"well": "B2"})
    assert prev["metrics"]["Total Count"] >= 1
    gate_ev = get_json("/api/gate/evaluate?well=B2")
    assert len(gate_ev["objects"]) >= 1

    # 4. Longitudinal 4PL growth tracking report
    rep = post_json("/api/results/report_growth", {"result_ids": seeded["result_ids"], "metric": "Mean Area (um^2)"})
    assert len(rep["timestamps"]) == 4
    assert len(rep["combined"]["fitted_y"]) == 60

    # 5. Composite PNG image endpoint
    with urllib.request.urlopen(f"{base}/api/image/well.png?scan_id={seeded['scan_ids'][-1]}&well=B2&show_objects=1") as resp:
      png = resp.read()
      assert png.startswith(b"\x89PNG")

    # 6. Export bundle (Tabular CSV + FCS)
    exp = post_json("/api/export/bundle", {"export_well": True, "export_object": True, "object_format": "FCS"})
    assert len(exp["files"]) == 2

    # 7. New features from scraped manuals: Presets, 4/8 um binning, Plate Profile Setup Focus, XML export, Diagnostics, Automation, Object Pick
    preset = post_json("/api/presets/apply", {"name": "3D Spheroid ECM Invasion (Matrigel)"})
    assert preset["scan_settings"]["application_name"] == "Spheroid Invasion"
    picked = post_json("/api/analyze/pick_object", {"well": "B2", "x_frac": 0.5, "y_frac": 0.5})
    assert "object_id" in picked
    cas_res = post_json("/api/analyze/export_xml", {})
    assert cas_res["path"].endswith(".cas")
    ccs_res = post_json("/api/gate/export_xml", {})
    assert ccs_res["path"].endswith(".ccs")
    diag_res = post_json("/api/help/diagnostics", {})
    assert diag_res["path"].endswith(".json")
    auto_res = post_json("/api/automation/toggle", {"active": True})
    assert auto_res["automation_active"] is True
    p_setup = post_json("/api/plate_profiles/setup_focus", {"name": "96-Well Revvity ULA-96U-020 Plate"})
    assert p_setup["load_z_mm"] > 1.0 and p_setup["hwaf_z_mm"] > 1.0

    # Verify 4 um/px & 8 um/px resolution downsampling
    session.runner.run(session.instrument.set_acquisition_resolution(4))
    f4 = session.runner.run(session.instrument.capture_raw_frame())
    assert (f4.width, f4.height) == (512, 512)
    session.runner.run(session.instrument.set_acquisition_resolution(8))
    f8 = session.runner.run(session.instrument.capture_raw_frame())
    assert (f8.width, f8.height) == (256, 256)
  finally:
    server.shutdown()
    session.shutdown()

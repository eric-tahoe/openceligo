"""Main desktop (PyQtWebEngine) and browser/CLI entrypoint for OpenCeligo."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import webbrowser
from pathlib import Path
from typing import Optional

from openceligo.hardware.calibration import discover_attached_hardware
from openceligo.web.server import start_server
from openceligo.web.session import CeligoWorkbenchSession


def _launch_desktop_window(url: str, session: CeligoWorkbenchSession) -> int:
  from PyQt5.QtCore import QUrl
  from PyQt5.QtWebEngineWidgets import QWebEngineView
  from PyQt5.QtWidgets import QApplication, QMainWindow

  app = QApplication(sys.argv)
  app.setApplicationName("OpenCeligo")

  win = QMainWindow()
  win.setWindowTitle("OpenCeligo — Image Cytometry & Organoid Workbench")
  win.resize(1440, 920)

  view = QWebEngineView(win)
  view.setUrl(QUrl(url))
  win.setCentralWidget(view)
  win.show()

  rc = app.exec_()
  session.shutdown()
  return int(rc)


def main(argv: Optional[list[str]] = None) -> int:
  parser = argparse.ArgumentParser(
    prog="openceligo",
    description="Open-source hardware control, calibration, and organoid cytometry suite for Nexcelom/Revvity Celigo.",
  )
  parser.add_argument("command", nargs="?", default="launch", choices=["launch", "discover", "demo"], help="Action to run")
  parser.add_argument("--data-dir", type=Path, default=None, help="Directory for SQLite DB, images, and configs")
  parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
  parser.add_argument("--port", type=int, default=8765, help="HTTP bind port")
  parser.add_argument("--browser", action="store_true", help="Open in web browser instead of PyQtWebEngine window")
  parser.add_argument("--headless", action="store_true", help="Run HTTP workbench server only without opening a GUI")
  parser.add_argument("--simulator", action="store_true", help="Force physics/organoid simulator even if hardware is attached")
  parser.add_argument("--hardware", action="store_true", help="Require physical FTDI Celigo hardware")
  args = parser.parse_args(argv)

  if args.command == "discover":
    rep = discover_attached_hardware()
    print(
      json.dumps(
        {
          "ftdi_devices": [d.__dict__ for d in rep.ftdi_devices],
          "cameras": [c.__dict__ for c in rep.cameras],
          "notes": rep.notes,
        },
        indent=2,
      )
    )
    return 0

  use_sim = True if args.simulator else (False if args.hardware else None)
  session = CeligoWorkbenchSession(data_dir=args.data_dir, use_simulator=use_sim)

  if args.command == "demo":
    session.seed_organoid_demo_timecourse()

  server = start_server(session, host=args.host, port=args.port)
  actual_port = server.server_address[1]
  url = f"http://{args.host}:{actual_port}/"
  print(f"OpenCeligo Workbench serving at {url} ({'Simulated' if session.instrument.is_simulated else 'Hardware'})")

  if args.headless:
    stop_event = __import__("threading").Event()
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    try:
      stop_event.wait()
    finally:
      server.shutdown()
      session.shutdown()
    return 0

  if args.browser:
    webbrowser.open(url)
    try:
      input("Press Enter to stop OpenCeligo server...\n")
    except (KeyboardInterrupt, EOFError):
      pass
    server.shutdown()
    session.shutdown()
    return 0

  try:
    return _launch_desktop_window(url, session)
  except Exception as exc:
    print(f"Desktop window unavailable ({exc}); opening browser at {url}")
    webbrowser.open(url)
    try:
      input("Press Enter to stop OpenCeligo server...\n")
    except (KeyboardInterrupt, EOFError):
      pass
    server.shutdown()
    session.shutdown()
    return 0


if __name__ == "__main__":
  raise SystemExit(main())

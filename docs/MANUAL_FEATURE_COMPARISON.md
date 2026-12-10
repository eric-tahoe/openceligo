# Manual Comparison & Feature Parity Audit

OpenCeligo was audited directly against three official Celigo reference documents saved locally in `docs/manuals/`:

1. [`manuals-plus-revvity-celigo.md`](manuals/manuals-plus-revvity-celigo.md) — Scraped from `https://manuals.plus/revvity/celigo-image-cytometer-manual`
2. [`celigo-user-guide-8001619-rev-m.txt`](manuals/celigo-user-guide-8001619-rev-m.txt) — Revvity Celigo User Guide `8001619 Rev M` (April 2024, Celigo v5.5)
3. [`celigo-applications-guide.txt`](manuals/celigo-applications-guide.txt) — Revvity Celigo Image Cytometer Applications Guide (2025)

---

## Feature-by-Feature Comparison

| Manual Feature | Reference Source | OpenCeligo Status |
|---|---|---|
| **Imaging Resolutions `1, 2, 4, 8 µm/px`** | `manuals.plus` Specifications | **Implemented** — Hardware `1x1` & `2x2` binning + block-average (BF) / additive (FL) `4 µm/px` & `8 µm/px` downsampling (`instrument.py`, `SCAN` tab) |
| **5 Optical Channels (BF + Blue 377/470, Green 483/536, Red 531/629, Far-Red 628/688)** | `manuals.plus` & `User Guide` | **Implemented** — Full filter-wheel + LED DAC + FL digital bit control |
| **Camera Generations (AVT Pike FireWire & Lumenera USB)** | `Rev I` Sec 2.2 / `PyLabRobot` | **Implemented** — Unified `LumeneraCameraBackend` (`liblucamapi`) + `AVTPikeCameraBackend` (`libdc1394`) + Organoid Optical Simulator |
| **No-PC Recovery & Calibration** | `Rev M` Ch 6 / Appendix D | **Implemented & Surpasses Vendor** — Built-in factory baseline + 4-Step Self-Calibration Wizard (Plate Corner/Skew, Flat-Field, Galvo 2D Cubic Polynomial, 5-Pt Focus Map) |
| **Focus Types & 8 Modes + Bright/Dark/Best Contrast** | `Rev M` Sec 6.7.4 | **Implemented** — `Hardware Auto Focus`, `Image Based Auto Focus` (`Fine`, `CoarseAndFine`, `BF-Mode1..6`), `Plate Map`, `None`, `Separate Focus Channel` |
| **Smooth S-Curve vs Fast Stage Motion + Settling Time** | `Rev M` Sec 6.7.2 | **Implemented** — EZStepper `moderate_s_acceleration` / `aj` S-curve mode for 3D organoids & EBs |
| **Plate Profiles (Appendix D + Revvity ULA-96U-020 / ULA-384U-020 / Greiner 675090 + Setup Focus Wizard)** | `manuals.plus` + `Rev M` App D | **Implemented** — Full catalog + Create/Copy/Edit Plate Profile Wizard + automated Setup Focus (`load_z_mm` & `hwaf_z_mm`) |
| **3D Organoid / Spheroid / Invasion Assays & Presets** | `manuals.plus` + `Apps Guide` p. 15–21 | **Implemented** — `Organoid Multi-Zone`, `Dark Object`, `Texture`, `Brightfield`, `Fluorescence`, `Cellpose AI`; Core Area, Invasion/Halo Area, Invasion Index, Smoothness, Form Factor, plus 7 1-click Assay Presets (`ASSAY_PRESETS`) |
| **Flow Gating (`Plots`, `Populations`, `Classes`, `Results`)** | `Rev M` Ch 8 | **Implemented** — Histograms, 2D Scatter, Log/Linear axes, `Range`/`Splitter`/`Quadrant`/`Rectangle`/`Ellipse`/`Polygon` gates, `AND/OR/XOR/NOT` logical populations, Bidirectional well-to-table picking |
| **Longitudinal 4PL Growth Tracking + Object-Level Reports** | `Rev M` Sec 9.5 | **Implemented** — 4PL curve fit + R² + 96-well mini-sparklines + Object-level histogram report |
| **Exports (`CSV Plate/Tabular`, `FCS 3.1`, `ICE`, `ACS`, `TIFF/PNG/JPEG/BMP`, `.cas/.ccs XML`, Diagnostic Bundle)** | `Rev M` Sec 1.6, 5.6, 7.11, 8.21, 9.7 | **Implemented** |
| **Automation Mode (`Start Automation` / `Exit Automation Mode`)** | `Rev M` Appendix B | **Implemented** (HOME toggle + REST API + `Plate Stacker` ready) |
| **Physical Plate Stacker Hardware Driver** | `manuals.plus` Plate Stacker | **Future / External** — Benchtop Celigo instrument control & REST automation triggers ready; third-party stacker/arm sequencing can invoke `/api/scan/start` & `/api/plate/unload` |

# OpenCeligo

**Open-source instrument control, self-calibration, and organoid image cytometry software recreating the Nexcelom / Revvity Celigo Cytometer (User Guide v5.2).**

Built for startups rescuing surplus Celigo instruments without the factory computer, vendor dongles, or $20k/year service contracts.

---

## Why OpenCeligo Goes Beyond PyLabRobot

| Capability | PyLabRobot (`pylabrobot.revvity.celigo`) | **OpenCeligo** |
|---|---|---|
| **No-PC / Missing `ConfigFiles/`** | Requires copying factory XMLs from vendor PC | **Built-in factory baseline + 4-step Self-Calibration Wizard** (Plate corner/theta, Galvo 2D cubic polynomial via phase correlation, Flat-field shading, 5-pt Plate Focus Map) |
| **Camera Hardware** | Lumenera USB (`liblucamapi`) only | **Dual Backend**: Lumenera USB **AND** **AVT Pike F-421B IEEE-1394b FireWire** (`libdc1394`) + Physics/Organoid Simulator |
| **Stage Motion Modes** | Fixed acceleration only | **Fast + Smooth S-Curve** motion (`moderate_s_acceleration`, `aj`) + Settling Time so organoids/EBs don't slosh |
| **Autofocus** | Single Laplacian `sharpness()` only | **Hardware Auto Focus (HWAF)**, **Plate Map**, **Image AF** across all **8 Focus Modes** (`Fine`, `CoarseAndFine`, `BF-Mode1..6`), **Bright Focus / Dark Focus / Best Contrast**, Channel Focus Offsets & Separate Focus Channel |
| **Acquisition Modes** | Basic well/region plans | **1 & 2 µm/px binning**, **Plate Alignment (1-Well / 4-Well)**, **Sampling** (1..16 FOVs), **Off-Axis** (384/1536), **Auto Exposure/Gain**, **FOV Feather Stitching** |
| **Organoid & Cell Analysis** | None (raw frames only) | **All 5 Celigo algorithms** (`Brightfield`, `Fluorescence`, `FL Confluence`, `Dark Object`, `Texture`) + **`Organoid Multi-Zone`** (Core vs Rim vs Budding) + optional **Cellpose AI**, Automatic/Original **Well Masking**, Table 4 metrics (`Form Factor`, `Smoothness`, `Aspect Ratio`, etc.) |
| **Flow Gating & Reports** | None | **Interactive Histograms & 2D Scatter Plots**, all 6 Gate types (`Range`, `Splitter`, `Quadrant`, `Rectangle`, `Ellipse`, `Polygon`), Logical Populations (`AND/OR/XOR/NOT`), Classes, Bidirectional Object Picking, **4-Parameter Logistic (4PL) Longitudinal Growth Curves** |
| **Exports & UI** | PGM / PNG frames only | **Light-Mode Desktop & Browser Workbench**, SQLite Experiment/Project/Batch DB, **Plate & Tabular CSV**, **binary FCS 3.1**, **ICE/ACS**, **TIFF/PNG/JPEG/BMP** |

---

## Quick Start

```bash
# 1. Inspect hardware (works safely without moving stage)
python -m openceligo.app discover

# 2. Launch with built-in 4-day 96-well organoid drug-response demo dataset
python -m openceligo.app demo

# 3. Launch normal desktop GUI (PyQtWebEngine) or browser mode
python -m openceligo.app
python -m openceligo.app --browser
```

See [`docs/HARDWARE_SETUP_NO_PC.md`](docs/HARDWARE_SETUP_NO_PC.md) for wiring up an eBay Celigo (both Lumenera USB and AVT Pike FireWire models) on Linux.

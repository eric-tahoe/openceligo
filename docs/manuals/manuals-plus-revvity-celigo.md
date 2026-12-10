# Revvity Celigo Image Cytometer Instruction Manual (Scraped from manuals.plus)

Source: `https://manuals.plus/revvity/celigo-image-cytometer-manual` (Saved locally for reference and feature parity audit)

---

## 1. Celigo Image Cytometer Overview

The benchtop Celigo image cytometry system provides high-throughput, whole-well imaging and quantitative data through image analysis in brightfield and up to four fluorescent channels, for a wide variety of cell-based assays. It is routinely used to investigate adherent and suspension cells, 3D tumor spheroids and colonies of iPSC and cancer stem cells. It is compatible with microplates from 6 to 1536-well and T-flask formats.

The workflow-based software provides concurrent imaging and analysis; kinetic analysis such as time-lapse growth tracking, flow cytometry-like gating analysis and reporting of cell populations. Cell images of specific populations may be displayed with color overlays.

- **Proprietary optics**: Whole-well images are captured moving the plate once per well (F-theta lens + galvanometric mirrors).
- **Illumination**: Flat illumination and excellent edge-to-edge contrast images every cell in every well (0–100,000 cells/96-well).
- **Image segmentation**: Brightfield and fluorescence algorithms for accurate segmentation of adherent and suspension cells.
- **Automation**: Integrates with robotic arms, plate stackers (up to 50 plates, 15s transfer rate), automated incubators, and liquid handlers.

---

## 2. Celigo Applications

- **Oncology**: Apoptosis, Cell cycle, Cell viability, DNA synthesis, Cytotoxicity, Cell migration, Cell morphology, Immunophenotyping, Metabolism, Wound healing, Chemotaxis.
- **Immuno-oncology**: Direct cell-mediated cytotoxicity, ADCC (Calcein AM+/PI-, % Specific Lysis), Complement-dependent cytotoxicity, Antibody-mediated cytotoxicity, DuetMab bispecific co-culture IC50.
- **3D Tumor Spheroid & Organoid Modeling**:
  - Growth tracking & Growth inhibition (ULA U-bottom 96/384-well plates)
  - Apoptosis & Viability (Caspase 3/7 + Hoechst, Calcein AM / PI)
  - Invasion & Migration (Matrigel invasion)
  - Patient-Derived Organoids (PDOs): Dome Method & Spin Method in 24- to 384-well plates, Propidium Iodide (PI) viability + BF overlay
- **Stem Cell Research**: iPS cell line generation, Embryoid body morphology, Stem cell marker analysis (e.g., Troponin-T + Hoechst gating).
- **Virology Assays**: Foci and plaque counting (HRP non-cytopathic, cytolytic clearing zones, GFP viral titer dilution curves), Antibody neutralization, Hemagglutination assay.
- **Cell Line Development & Gene Editing (CRISPR/Cas9)**: Single cell detection, Transfection/transduction efficiency, Single cell to single colony / single tumorsphere monitoring, Cell secretion, Hybridoma screening, Routine QC.

---

## 3. Optical, Resolution & Hardware Specifications

- **Illumination / Optics**:
  - 1 LED-based enhanced brightfield imaging channel with uniform well illumination
  - 4 LED-based fluorescent channels
  - Proprietary F-theta lens + Galvanometric mirrors
  - Large chip CCD/CMOS camera (`2024x2024` / `2048x2048` pixels)
  - **1, 2, 4, or 8 µm/pixel resolution** (note: 4 µm/px = 4x4 binning and 8 µm/px = 8x8 binning!)
- **Fluorescent Channels**:
  - **Blue**: Excitation `377/50 nm`, Dichroic `409 nm`, Emission `470/22 nm` (or `447`) — Hoechst, DAPI, Tracer Blue
  - **Green**: Excitation `483/32 nm`, Dichroic `509 nm`, Emission `536/40 nm` — FITC, Calcein AM, GFP, AlexaFluor 488, Caspase 3/7, CFSE
  - **Red**: Excitation `531/40 nm`, Dichroic `593 nm`, Emission `629/53 nm` — R-PE, PI, Texas Red, AlexaFluor 568
  - **Far-Red**: Excitation `628/40 nm` (632), Dichroic `660 nm`, Emission `688/31 nm` (692) — DRAQ5, AlexaFluor 647
- **Scan Speed Benchmarks**:
  - 24-well plate (1 img/well, 2 µm/px): < 7 min
  - 96-well plate (16 img/well, 2 µm/px): < 3.5 min; (16 img/well, 1 µm/px): < 5 min
  - 384-well plate (1 img/well, 2 µm/px): < 2 min; (4 img/well, 2 µm/px): < 7 min
- **Supported Plates Highlighted**:
  - 6-Well: BD Falcon 353046, Corning 3516
  - 12-Well: Corning 3513
  - 24-Well: Corning 3524, Revvity Visiplate 1450606 (Black)
  - 96-Well: **Revvity ULA-96U-020** (Clear, round bottom), Corning 3603, Greiner 655090, **Greiner 675090** (White, half-area)
  - 384-Well: **Revvity ULA-384U-020** (Clear, round bottom), Corning 3542, Corning 3680, Corning 3764
  - 1536-Well: Corning 3838
- **Dimensions & Power**: 19.5" W × 16" H × 24" D (49.5 × 40 × 61 cm), 117 lbs (53 kg), 110–220 VAC 50–60 Hz.
- **Reagent Kits**: ViaStain AO/PI (`CS2-0106`), Calcein AM (`CS1-0119`), Calcein AM/PI (`CSK-0118`), Calcein AM/PI/Hoechst (`CSK-V0006-1`), Hoechst/PI (`CSK-V0005-1`), Live Caspase 3/7 (`CS1-V0002-1`), Annexin V-FITC (`CS1-0114`), CMFDA, CFSE, Tracer Blue.

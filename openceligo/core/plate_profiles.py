"""Complete ANSI/SLAS & Celigo v5.2 Appendix D Plate, Flask, Dish, and Slide Profiles."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class PlateProfile:
  """Physical geometry and metadata matching Celigo Appendix D plate profiles."""

  name: str
  category: str  # "6-Well", "12-Well", "24-Well", "48-Well", "96-Well", "384-Well", "1536-Well", "1-Well", "TC Flasks", "Holders"
  manufacturer: str
  wells: int
  rows: int
  cols: int
  well_type: str  # "Clear", "Black", "Black, White", "U-bottom", "Half Area, Black", etc.
  support_status: str  # "Supported" | "Unsupported"
  compatibles: Tuple[str, ...] = ()
  well_shape: str = "circle"  # "circle" | "square" | "rect"
  bottom_type: str = "flat"  # "flat" | "u_bottom" | "low_attach"
  plate_length_mm: float = 127.76
  plate_width_mm: float = 85.48
  a1_x_mm: float = 14.38
  a1_y_mm: float = 11.24
  pitch_x_mm: float = 9.0
  pitch_y_mm: float = 9.0
  well_diameter_mm: float = 6.86
  well_height_mm: float = 10.9
  bottom_thickness_mm: float = 1.0
  supports_plate_alignment: bool = False
  supports_sampling: bool = True
  supports_off_axis: bool = False
  default_fov_grid: Tuple[int, int] = (4, 4)
  load_z_mm: Optional[float] = None
  hwaf_z_mm: Optional[float] = None

  @property
  def well_area_mm2(self) -> float:
    if self.well_shape == "square":
      return self.well_diameter_mm * self.well_diameter_mm
    r = self.well_diameter_mm / 2.0
    return 3.141592653589793 * r * r

  def well_center_sample_mm(self, row: int, col: int) -> Tuple[float, float]:
    """Return sample-relative (top-left origin, +X right, +Y down) well center in mm."""
    return (
      self.a1_x_mm + col * self.pitch_x_mm,
      self.a1_y_mm + row * self.pitch_y_mm,
    )

  def well_name(self, row: int, col: int) -> str:
    if self.rows <= 26:
      row_label = chr(ord("A") + row)
    else:
      # 1536-well plates (32 rows: A..Z, AA..AF)
      first = (row // 26) - 1
      second = row % 26
      row_label = (chr(ord("A") + first) if first >= 0 else "") + chr(ord("A") + second)
    return f"{row_label}{col + 1}"

  def parse_well_name(self, well: str) -> Tuple[int, int]:
    s = well.strip().upper()
    idx = 0
    while idx < len(s) and s[idx].isalpha():
      idx += 1
    if idx == 0 or idx == len(s):
      raise ValueError(f"Invalid well name: {well!r}")
    row_str, col_str = s[:idx], s[idx:]
    if len(row_str) == 1:
      row = ord(row_str) - ord("A")
    elif len(row_str) == 2:
      row = (ord(row_str[0]) - ord("A") + 1) * 26 + (ord(row_str[1]) - ord("A"))
    else:
      raise ValueError(f"Invalid well row: {well!r}")
    col = int(col_str) - 1
    if not (0 <= row < self.rows and 0 <= col < self.cols):
      raise ValueError(f"Well {well!r} is out of bounds for {self.name} ({self.rows}x{self.cols})")
    return row, col

  def all_well_names(self) -> List[str]:
    return [self.well_name(r, c) for r in range(self.rows) for c in range(self.cols)]


def _build_default_profiles() -> List[PlateProfile]:
  profiles: List[PlateProfile] = []

  # 6-Well (3x2, pitch ~39.12 mm, diameter ~34.8 mm)
  for name, mfr, compat, status in [
    ("6-Well BD Falcon 353046 Plate", "Corning", ("353224", "353934", "353846", "351146", "353502"), "Supported"),
    ("6-Well Corning 3516 Plate", "Corning", ("3471", "3506", "3335"), "Supported"),
    ("6-Well CytoOne CC7682-7506 Plate", "CytoOne", (), "Supported"),
    ("6-Well Greiner 657160 Plate", "Greiner", ("657185", "657165"), "Supported"),
    ("6-Well Nunc 140675 Plate", "Thermo", (), "Supported"),
  ]:
    profiles.append(
      PlateProfile(
        name=name,
        category="6-Well",
        manufacturer=mfr,
        wells=6,
        rows=2,
        cols=3,
        well_type="Clear",
        support_status=status,
        compatibles=compat,
        a1_x_mm=24.76,
        a1_y_mm=23.16,
        pitch_x_mm=39.12,
        pitch_y_mm=39.12,
        well_diameter_mm=34.8,
        default_fov_grid=(18, 18),
      )
    )

  # 12-Well (4x3, pitch ~26.01 mm, diameter ~22.1 mm)
  for name, mfr, compat, status in [
    ("12-Well BD Falcon 353043 Plate", "Corning", ("353224", "351143", "353503"), "Supported"),
    ("12-Well Corning 3513 Plate", "Corning", ("3336", "3512"), "Supported"),
    ("12-Well CytoOne CC7682-7512 Plate", "CytoOne", (), "Supported"),
    ("12-Well Nunc 150628 Plate", "Thermo Scientific", (), "Unsupported"),
  ]:
    profiles.append(
      PlateProfile(
        name=name,
        category="12-Well",
        manufacturer=mfr,
        wells=12,
        rows=3,
        cols=4,
        well_type="Clear",
        support_status=status,
        compatibles=compat,
        a1_x_mm=24.94,
        a1_y_mm=16.79,
        pitch_x_mm=26.01,
        pitch_y_mm=26.01,
        well_diameter_mm=22.1,
        default_fov_grid=(12, 12),
      )
    )

  # 24-Well (6x4, pitch ~19.3 mm, diameter ~15.6 mm)
  for name, mfr, wtype, compat, status in [
    ("24-Well BD Falcon 353047 Plate", "Corning", "Clear", ("353226", "353935", "353847", "351147", "358115", "354723", "356723", "354775", "356775", "353504"), "Supported"),
    ("24-Well Corning 3524 Plate", "Corning", "Clear", ("3337", "3526", "3527", "3573"), "Supported"),
    ("24-Well CytoOne CC7682-7524 Plate", "CytoOne", "Clear", (), "Supported"),
    ("24-Well Greiner 662160 Plate", "Greiner", "Clear", ("662102", "622165"), "Supported"),
    ("24-Well Nunc 142475 Plate", "Thermo Scientific", "Clear", (), "Unsupported"),
    ("24-Well PE Visiplate 1450606 Plate", "Perkin Elmer", "Black", (), "Supported"),
    ("24-Well Seahorse XF24 Plate", "Seahorse Biosciences", "Clear", (), "Supported"),
  ]:
    profiles.append(
      PlateProfile(
        name=name,
        category="24-Well",
        manufacturer=mfr,
        wells=24,
        rows=4,
        cols=6,
        well_type=wtype,
        support_status=status,
        compatibles=compat,
        a1_x_mm=17.46,
        a1_y_mm=13.78,
        pitch_x_mm=19.3,
        pitch_y_mm=19.3,
        well_diameter_mm=15.6,
        default_fov_grid=(8, 8),
      )
    )

  # 48-Well (8x6, pitch ~13.08 mm, diameter ~11.0 mm)
  for name, mfr, compat, status in [
    ("48-Well Corning 3548 Plate", "Corning", (), "Supported"),
    ("48-Well Greiner 677180 Plate", "Greiner", ("677102", "677165"), "Supported"),
    ("48-Well Nunc 150687 Plate", "Thermo Scientific", (), "Unsupported"),
  ]:
    profiles.append(
      PlateProfile(
        name=name,
        category="48-Well",
        manufacturer=mfr,
        wells=48,
        rows=6,
        cols=8,
        well_type="Clear",
        support_status=status,
        compatibles=compat,
        a1_x_mm=18.18,
        a1_y_mm=10.08,
        pitch_x_mm=13.08,
        pitch_y_mm=13.08,
        well_diameter_mm=11.0,
        default_fov_grid=(6, 6),
      )
    )

  # 96-Well (12x8, pitch 9.0 mm, diameter ~6.86 mm, half-area ~4.5 mm)
  nine_six_specs = [
    ("96-Well BD Falcon 351177 Plate", "Corning", "U-bottom", (), "u_bottom", 6.4, False),
    ("96-Well BD Falcon 353072 Plate", "Corning", "Clear", ("353916", "353936", "353075", "351172", "354407", "354429", "354461", "356461", "354516", "356516", "354607", "356698", "356690", "354689", "356689", "354409", "354410", "354670", "354596", "354657"), "flat", 6.86, False),
    ("96-Well BD Falcon 353219 Plate", "Corning", "Black, White", ("353377",), "flat", 6.58, True),
    ("96-Well BD Falcon 354640 Plate", "Corning", "Black, White", ("354650", "356650", "354651", "356651", "356701", "356693", "354649", "356649", "356640", "356700", "356692", "356717"), "flat", 6.58, True),
    ("96-Well BD Falcon 356717 Plate", "Corning", "Black", ("354717",), "flat", 6.58, True),
    ("96-Well Corning 3596 Plate", "Corning", "Clear", ("3300", "3474", "3595", "3598", "3599", "3585", "3628", "3841"), "flat", 6.86, False),
    ("96-Well Corning 3603 Plate", "Corning", "Black, White", ("3604", "3610", "3631", "3632", "3651", "3843", "3842", "3903", "3904", "3601", "3635", "3340"), "flat", 6.58, True),
    ("96-Well Corning 3696 Plate", "Corning", "Half Area, Black", ("3686", "3688", "3690", "3693", "3694", "3695", "3697"), "flat", 4.5, True),
    ("96-Well Corning 7007 Plate", "Corning", "U-bottom", (), "u_bottom", 6.4, False),
    ("96-Well Greiner 650185 Plate", "Greiner", "U-bottom", (), "u_bottom", 6.4, False),
    ("96-Well Greiner 655087 Plate", "Greiner", "Black", ("655088",), "flat", 6.58, True),
    ("96-Well Greiner 655090 Plate", "Greiner", "Black, White", ("655087", "655097", "655946", "655948", "655936", "655956", "655098", "655094", "655944"), "flat", 6.58, True),
    ("96-Well Greiner 655161 Plate", "Greiner", "Clear", ("655101", "655192"), "flat", 6.86, False),
    ("96-Well Greiner 655180 Plate", "Greiner", "Clear, chimney", ("655182", "655185", "655940", "655930", "655950"), "flat", 6.86, False),
    ("96-Well Greiner 675090 Plate", "Greiner", "White, half-area", ("675986", "67509x"), "flat", 4.5, True),
    ("96-Well Greiner 675986 Plate", "Greiner", "Half Area, Black", ("67509x",), "flat", 4.5, True),
    ("96-Well Nexcelom3D ULA-96U Plate", "Nexcelom Bioscience", "Clear, U-bottom", ("ULA-96U", "ULA-96U-020"), "u_bottom", 6.5, False),
    ("96-Well Revvity ULA-96U-020 Plate", "Revvity", "Clear, round bottom", ("ULA-96U", "ULA-96U-020"), "u_bottom", 6.5, False),
    ("96-Well Nunc 167008 Plate", "Thermo", "Clear", (), "flat", 6.86, False),
    ("96-Well PE Isoplate 6005050 Plate", "Perkin Elmer", "Black", (), "flat", 6.58, True),
    ("96-Well PE Viewplate 6005225 Plate", "Perkin Elmer", "Black", (), "flat", 6.58, True),
    ("96-Well Seahorse FX96 Plate", "Seahorse Bioscience", "Black", (), "flat", 6.58, True),
  ]
  for name, mfr, wtype, compat, btype, diam, align in nine_six_specs:
    profiles.append(
      PlateProfile(
        name=name,
        category="96-Well",
        manufacturer=mfr,
        wells=96,
        rows=8,
        cols=12,
        well_type=wtype,
        support_status="Supported",
        compatibles=compat,
        bottom_type=btype,
        a1_x_mm=14.38,
        a1_y_mm=11.24,
        pitch_x_mm=9.0,
        pitch_y_mm=9.0,
        well_diameter_mm=diam,
        supports_plate_alignment=align,
        default_fov_grid=(3, 3) if diam < 5.0 else (4, 4),
      )
    )

  # 384-Well (24x16, pitch 4.5 mm, square ~3.3 mm or round ~3.1 mm)
  three_eight_four_specs = [
    ("384-Well BD Falcon 353962 Plate", "Corning", "Clear", (), "square", "flat", 3.3, False),
    ("384-Well Corning 3542 Plate", "Corning", "Low vol, Black", ("3540",), "circle", "flat", 2.8, True),
    ("384-Well Corning 3680 Plate", "Corning", "Clear", ("3640", "3844", "3700", "3701", "3702"), "square", "flat", 3.6, False),
    ("384-Well Corning 3764 Plate", "Corning", "Black, White", ("3653", "3655", "3846", "3845", "3706", "3707", "3711", "3683", "3712"), "square", "flat", 3.3, True),
    ("384-Well Corning 3827 Plate", "Corning", "Low attach", (), "circle", "low_attach", 3.2, False),
    ("384-Well Greiner 781091 Plate", "Greiner", "Black", ("781098", "781095", "781094", "781944", "781090", "781096", "781097", "781946", "781948", "781936", "781956"), "square", "flat", 3.3, True),
    ("384-Well Greiner 781182 Plate", "Greiner", "Clear", ("781185", "781186", "781061", "781940", "781930", "781950"), "square", "flat", 3.6, False),
    ("384-Well Nexcelom3D ULA-384U Plate", "Nexcelom Bioscience", "U-bottom", ("ULA-384U-020",), "circle", "u_bottom", 3.1, False),
    ("384-Well Revvity ULA-384U-020 Plate", "Revvity", "Clear, round bottom", ("ULA-384U", "ULA-384U-020"), "circle", "u_bottom", 3.1, False),
  ]
  for name, mfr, wtype, compat, shape, btype, diam, align in three_eight_four_specs:
    profiles.append(
      PlateProfile(
        name=name,
        category="384-Well",
        manufacturer=mfr,
        wells=384,
        rows=16,
        cols=24,
        well_type=wtype,
        support_status="Supported",
        compatibles=compat,
        well_shape=shape,
        bottom_type=btype,
        a1_x_mm=12.13,
        a1_y_mm=8.99,
        pitch_x_mm=4.5,
        pitch_y_mm=4.5,
        well_diameter_mm=diam,
        supports_plate_alignment=align,
        supports_sampling=(shape == "square"),
        supports_off_axis=True,
        default_fov_grid=(2, 2) if shape == "square" else (1, 1),
      )
    )

  # 1536-Well (48x32, pitch 2.25 mm)
  for name, mfr, wtype, compat in [
    ("1536-Well BD Falcon 356771 Plate", "Corning", "Black", ()),
    ("1536-Well Corning 3838 Plate", "Corning", "Black, White", ("3833", "3836", "3893")),
    ("1536-Well Greiner 789866 Plate", "Greiner", "Black", ("789896",)),
  ]:
    profiles.append(
      PlateProfile(
        name=name,
        category="1536-Well",
        manufacturer=mfr,
        wells=1536,
        rows=32,
        cols=48,
        well_type=wtype,
        support_status="Supported",
        compatibles=compat,
        well_shape="square",
        a1_x_mm=11.005,
        a1_y_mm=7.865,
        pitch_x_mm=2.25,
        pitch_y_mm=2.25,
        well_diameter_mm=1.63,
        supports_plate_alignment=False,
        supports_sampling=False,
        supports_off_axis=True,
        default_fov_grid=(1, 1),
      )
    )

  # 1-Well Omnitray
  profiles.append(
    PlateProfile(
      name="1-Well Nunc Omnitray",
      category="1-Well",
      manufacturer="ThermoFisher",
      wells=1,
      rows=1,
      cols=1,
      well_type="Clear",
      support_status="Supported",
      compatibles=("242811",),
      well_shape="rect",
      a1_x_mm=63.88,
      a1_y_mm=42.74,
      pitch_x_mm=100.0,
      pitch_y_mm=70.0,
      well_diameter_mm=80.0,
      supports_sampling=False,
      default_fov_grid=(12, 8),
    )
  )

  # TC Flasks
  for name, mfr, wells, rows, cols, status in [
    ("T25 BD Falcon 353014 Flask", "Corning", 480, 20, 24, "Supported"),
    ("T25 BD Falcon 353014 Flask - Single View", "Corning", 1, 1, 1, "Supported"),
    ("T25 Corning 430639 Flask", "Corning", 441, 21, 21, "Unsupported"),
    ("T25 Greiner 690175 Flask", "Greiner", 480, 20, 24, "Supported"),
    ("T25 Greiner 690175 Flask - Single View", "Greiner", 1, 1, 1, "Supported"),
    ("T75 BD Falcon 353136 Flask", "Corning", 168, 12, 14, "Supported"),
    ("T75 BD Falcon 353136 Flask - Single View", "Corning", 1, 1, 1, "Supported"),
    ("T75 Corning 430641 Flask", "Corning", 168, 12, 14, "Unsupported"),
  ]:
    profiles.append(
      PlateProfile(
        name=name,
        category="TC Flasks",
        manufacturer=mfr,
        wells=wells,
        rows=rows,
        cols=cols,
        well_type="Clear",
        support_status=status,
        well_shape="square",
        a1_x_mm=30.0 if wells > 1 else 63.88,
        a1_y_mm=20.0 if wells > 1 else 42.74,
        pitch_x_mm=2.0,
        pitch_y_mm=2.0,
        well_diameter_mm=2.0 if wells > 1 else 50.0,
        supports_sampling=False,
        default_fov_grid=(1, 1) if wells > 1 else (12, 8),
      )
    )

  # Holders & Dishes
  for name, mfr, wells, rows, cols, compat in [
    ("1-Slide holder (2/3 cover slip)", "Nexcelom Bioscience", 1, 1, 1, ()),
    ("1-Slide Holder (square cover slip)", "Nexcelom Bioscience", 1, 1, 1, ()),
    ("4-Slide Holder (2/3 cover slip)", "Nexcelom Bioscience", 4, 1, 4, ()),
    ("4-Slide Holder (square cover slip)", "Nexcelom Bioscience", 4, 1, 4, ()),
    ("BD Falcon 353003 Dish", "Corning", 1, 1, 1, ("353803",)),
  ]:
    profiles.append(
      PlateProfile(
        name=name,
        category="Holders",
        manufacturer=mfr,
        wells=wells,
        rows=rows,
        cols=cols,
        well_type="Clear",
        support_status="Supported",
        compatibles=compat,
        well_shape="circle" if "Dish" in name else "rect",
        a1_x_mm=25.0 if cols > 1 else 63.88,
        a1_y_mm=42.74,
        pitch_x_mm=26.0,
        pitch_y_mm=26.0,
        well_diameter_mm=55.0 if "Dish" in name else 24.0,
        supports_sampling=False,
        default_fov_grid=(8, 8) if "Dish" in name else (4, 8),
      )
    )

  return profiles


DEFAULT_PLATE_PROFILES: List[PlateProfile] = _build_default_profiles()
PLATE_PROFILE_BY_NAME: Dict[str, PlateProfile] = {p.name: p for p in DEFAULT_PLATE_PROFILES}
PLATE_CATEGORIES: List[str] = [
  "96-Well",
  "384-Well",
  "24-Well",
  "6-Well",
  "12-Well",
  "48-Well",
  "1536-Well",
  "1-Well",
  "TC Flasks",
  "Holders",
]


def profiles_for_category(category: str) -> List[PlateProfile]:
  return [p for p in DEFAULT_PLATE_PROFILES if p.category == category]

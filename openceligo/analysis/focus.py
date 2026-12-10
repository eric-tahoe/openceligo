"""Autofocus metrics (Bright Focus, Dark Focus, Best Contrast) & all 8 Celigo Focus Modes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict
import numpy as np
from scipy import ndimage


@dataclass(frozen=True)
class FocusModeSpec:
  name: str
  algorithms: int
  approx_time_s: int
  max_z_range_um: float
  total_positions: int


# User Guide Section 6.7.4.3 Table (Page 59)
FOCUS_MODES: Dict[str, FocusModeSpec] = {
  "Fine": FocusModeSpec("Fine", 1, 3, 77.0, 9),
  "CoarseAndFine": FocusModeSpec("CoarseAndFine", 2, 9, 200.0, 22),
  "BF-Mode1": FocusModeSpec("BF-Mode1", 1, 5, 190.0, 22),
  "BF-Mode2": FocusModeSpec("BF-Mode2", 2, 8, 190.0, 33),
  "BF-Mode3": FocusModeSpec("BF-Mode3", 1, 3, 18.0, 11),
  "BF-Mode4": FocusModeSpec("BF-Mode4", 3, 14, 200.0, 46),
  "BF-Mode5": FocusModeSpec("BF-Mode5", 2, 11, 200.0, 35),
  "BF-Mode6": FocusModeSpec("BF-Mode6", 1, 6, 200.0, 13),
}


def compute_focus_score(image: np.ndarray, target_plane: str = "Bright Focus") -> float:
  """Score focus sharpness/contrast according to Celigo Target Focal Plane (Page 54, 57, 62).

  - `Best Contrast`: Tenengrad gradient energy + Laplacian variance (fluorescence & high-contrast).
  - `Bright Focus`: Rewards bright cell/organoid centers surrounded by crisp dark edges (Fig. 58 left).
  - `Dark Focus`: Rewards sharp dark cell/organoid interiors against uniform background (Fig. 58 right).
  """
  arr = image.astype(np.float32)
  h, w = arr.shape[:2]
  if h > 512 or w > 512:
    step = max(1, min(h, w) // 512)
    arr = arr[::step, ::step]
  # Crop center 60% to avoid outer well-wall meniscus dominating focus
  ch0, ch1 = arr.shape[0] // 5, arr.shape[0] - arr.shape[0] // 5
  cw0, cw1 = arr.shape[1] // 5, arr.shape[1] - arr.shape[1] // 5
  roi = arr[ch0:ch1, cw0:cw1]
  if roi.size < 64:
    roi = arr

  gx = ndimage.sobel(roi, axis=1)
  gy = ndimage.sobel(roi, axis=0)
  tenengrad = float(np.mean(gx * gx + gy * gy))

  if target_plane == "Best Contrast":
    lap = ndimage.laplace(roi)
    return tenengrad + 0.5 * float(np.var(lap))

  # Bandpass difference-of-Gaussians highlights cell-sized structures vs slow shading
  bg = ndimage.gaussian_filter(roi, sigma=12.0)
  fg = ndimage.gaussian_filter(roi, sigma=1.2)
  diff = fg - bg
  if target_plane == "Bright Focus":
    # Positive peaks (bright cell centers) + strong dark borders
    bright_peaks = float(np.mean(np.maximum(diff, 0.0) ** 2))
    dark_rings = float(np.mean(np.maximum(-diff, 0.0) ** 1.5))
    return 0.65 * bright_peaks + 0.35 * tenengrad + 0.1 * dark_rings
  if target_plane == "Dark Focus":
    # Negative absorption troughs (dark cells/organoids) + edge crispness
    dark_absorption = float(np.mean(np.maximum(-diff, 0.0) ** 2))
    return 0.70 * dark_absorption + 0.30 * tenengrad
  return tenengrad

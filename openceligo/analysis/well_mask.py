"""Automatic and Original circular well-edge detection & masking (Section 7.7.1)."""

from __future__ import annotations

from typing import Tuple
import numpy as np
from scipy import ndimage
from skimage.transform import hough_circle


def detect_well_circle(
  image: np.ndarray,
  expected_radius_px: Optional_float = None,
) -> Tuple[float, float, float]:
  """Locate circular well wall boundary (cx, cy, radius_px) from brightfield meniscus minima."""
  h, w = image.shape[:2]
  scale = max(1, max(h, w) // 128)
  small = image[::scale, ::scale].astype(np.float32)
  sh, sw = small.shape

  exp_r = (expected_radius_px / scale) if expected_radius_px else (min(sh, sw) * 0.45)
  # Well wall produces strong dark ring & radial gradient near expected radius
  smooth = ndimage.gaussian_filter(small, sigma=1.2)
  gx = ndimage.sobel(smooth, axis=1)
  gy = ndimage.sobel(smooth, axis=0)
  grad = np.hypot(gx, gy)

  # Suppress inner center (< 65% of expected radius) so organoids don't confuse circle finder
  yy, xx = np.ogrid[:sh, :sw]
  dist_center = np.hypot(xx - sw / 2.0, yy - sh / 2.0)
  ring_band = (dist_center > exp_r * 0.65) & (dist_center < exp_r * 1.18)
  edge_bin = (grad > np.percentile(grad[ring_band], 84) if np.any(ring_band) else grad > np.percentile(grad, 88)) & ring_band

  radii = np.linspace(max(8, exp_r * 0.88), min(min(sh, sw) * 0.52, exp_r * 1.10), 5).astype(int)
  radii = np.unique(np.maximum(8, radii))
  if len(radii) > 0 and np.any(edge_bin):
    hspaces = hough_circle(edge_bin, radii)
    r_idx, cy_i, cx_i = np.unravel_index(int(np.argmax(hspaces)), hspaces.shape)
    if float(hspaces[r_idx, cy_i, cx_i]) > 0.05:
      return float(cx_i * scale), float(cy_i * scale), float(radii[r_idx] * scale)

  return w / 2.0, h / 2.0, float(exp_r * scale)


Optional_float = float | None


def build_well_mask(
  image: np.ndarray,
  well_mask_enabled: bool = True,
  mode: str = "Automatic",
  percent_well_mask: float = 100.0,
  expected_radius_px: Optional_float = None,
) -> Tuple[np.ndarray, Tuple[float, float, float]]:
  """Build boolean well mask & return `(mask, (cx, cy, radius_px))`."""
  h, w = image.shape[:2]
  if not well_mask_enabled:
    return np.ones((h, w), dtype=bool), (w / 2.0, h / 2.0, min(w, h) / 2.0)

  if mode == "Automatic":
    cx, cy, base_r = detect_well_circle(image, expected_radius_px=expected_radius_px)
  else:
    cx, cy = w / 2.0, h / 2.0
    base_r = expected_radius_px if expected_radius_px else min(w, h) * 0.45

  scaled_r = max(1.0, base_r * (percent_well_mask / 100.0))
  yy, xx = np.ogrid[:h, :w]
  mask = ((xx - cx) ** 2 + (yy - cy) ** 2) <= (scaled_r ** 2)
  return mask, (cx, cy, scaled_r)

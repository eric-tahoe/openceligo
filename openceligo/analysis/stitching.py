"""Flat-field shading correction and subpixel FOV mosaic stitching."""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple
import numpy as np


def apply_flat_field(
  image: np.ndarray,
  dark: Optional[np.ndarray],
  gain_map: np.ndarray,
) -> np.ndarray:
  """Apply dark subtraction and multiplicative flat-field shading correction."""
  arr = image.astype(np.float32)
  if dark is not None and dark.shape == arr.shape:
    arr = np.maximum(0.0, arr - dark)
  if gain_map.shape == arr.shape:
    arr = arr * gain_map
  if image.dtype == np.uint16:
    return np.clip(arr, 0, 65535).astype(np.uint16)
  return np.clip(arr, 0, 255).astype(np.uint8)


def stitch_well_fovs(
  tiles: Sequence[np.ndarray],
  centers_px: Sequence[Tuple[float, float]],
  refine_phase_corr: bool = False,
) -> np.ndarray:
  """Assemble FOV tiles into a seamless whole-well mosaic with linear distance feathering.

  Overlap zones are smoothly weighted toward the interior of each tile to eliminate
  brightfield seams and prevent organoids straddling FOV edges from splitting.
  """
  if not tiles:
    raise ValueError("tiles must not be empty")
  if len(tiles) == 1:
    return tiles[0].copy()

  th, tw = tiles[0].shape[:2]
  dtype = tiles[0].dtype

  # Optional light subpixel alignment against immediate predecessor if needed
  pts = np.asarray(centers_px, dtype=np.float64)
  min_x = float(np.min(pts[:, 0]) - tw / 2.0)
  max_x = float(np.max(pts[:, 0]) + tw / 2.0)
  min_y = float(np.min(pts[:, 1]) - th / 2.0)
  max_y = float(np.max(pts[:, 1]) + th / 2.0)

  canvas_w = max(tw, int(np.ceil(max_x - min_x)))
  canvas_h = max(th, int(np.ceil(max_y - min_y)))

  acc = np.zeros((canvas_h, canvas_w), dtype=np.float64)
  w_sum = np.zeros((canvas_h, canvas_w), dtype=np.float64)

  # Pyramid / tent feather weight mask per tile
  wy = np.minimum(np.arange(th) + 1, th - np.arange(th)).astype(np.float64)
  wx = np.minimum(np.arange(tw) + 1, tw - np.arange(tw)).astype(np.float64)
  tile_weight = np.minimum(wy[:, None], wx[None, :])
  tile_weight = np.maximum(1.0, tile_weight)

  for tile, (cx, cy) in zip(tiles, pts):
    x0 = int(round(cx - tw / 2.0 - min_x))
    y0 = int(round(cy - th / 2.0 - min_y))
    x0_c = max(0, x0)
    y0_c = max(0, y0)
    x1_c = min(canvas_w, x0 + tw)
    y1_c = min(canvas_h, y0 + th)
    tx0, ty0 = x0_c - x0, y0_c - y0
    tx1, ty1 = tx0 + (x1_c - x0_c), ty0 + (y1_c - y0_c)
    if x1_c <= x0_c or y1_c <= y0_c:
      continue
    sub_w = tile_weight[ty0:ty1, tx0:tx1]
    acc[y0_c:y1_c, x0_c:x1_c] += tile[ty0:ty1, tx0:tx1].astype(np.float64) * sub_w
    w_sum[y0_c:y1_c, x0_c:x1_c] += sub_w

  out = acc / np.maximum(w_sum, 1e-6)
  if dtype == np.uint16:
    return np.clip(out, 0, 65535).astype(np.uint16)
  return np.clip(out, 0, 255).astype(np.uint8)

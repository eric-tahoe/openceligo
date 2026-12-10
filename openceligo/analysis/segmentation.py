"""Image segmentation engines matching Celigo v5.2 + advanced 3D Organoid AI.

Implements all 5 Celigo algorithms (Section 7.7.2 p. 95):
- `Brightfield` (bright center + dark ring cells)
- `Fluorescence` (background-subtracted bright objects)
- `FL Confluence` (large fluorescent areas / colonies)
- `Dark Object` (dense brightfield spheroids/organoids)
- `Texture` (local texture energy — Celigo's mammosphere/organoid mode!)

Plus superior open-source modes:
- `Organoid Multi-Zone`: multi-scale texture + dark-core + brightfield edge fusion with
  morphological hole-fill, small-debris pruning, and optional core/bud decomposition
- `Cellpose AI`: optional deep-learning segmentation when `cellpose` is installed, with
  automatic fallback to `Organoid Multi-Zone`
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple
import numpy as np
from scipy import ndimage
from skimage import filters, morphology, segmentation

from openceligo.core.models import IdentificationSettings


@dataclass
class SegmentationOutput:
  labels: np.ndarray          # int32 labeled instance mask (0 = background)
  binary_mask: np.ndarray     # bool mask
  preprocessed: np.ndarray    # float32 / uint8 pre-processed image
  background: np.ndarray      # float32 / uint8 estimated background image
  well_mask: np.ndarray       # bool well mask
  core_mask: Optional[np.ndarray] = None  # dense/necrotic organoid core mask


def _precision_scale(precision: str) -> float:
  p = precision.strip().lower()
  if p == "low":
    return 0.25
  if p == "medium":
    return 0.5
  return 1.0


def _downsample(arr: np.ndarray, scale: float) -> np.ndarray:
  if scale >= 0.99:
    return arr
  step = max(1, round(1.0 / scale))
  return arr[::step, ::step]


def _upsample_labels(labels_small: np.ndarray, target_shape: Tuple[int, int]) -> np.ndarray:
  if labels_small.shape == target_shape:
    return labels_small
  th, tw = target_shape
  sh, sw = labels_small.shape
  yy = np.clip((np.arange(th) * sh) // th, 0, sh - 1)
  xx = np.clip((np.arange(tw) * sw) // tw, 0, sw - 1)
  return labels_small[yy[:, None], xx[None, :]]


def _remove_small(mask: np.ndarray, min_pixels: int) -> np.ndarray:
  try:
    return morphology.remove_small_objects(mask, min_size=min_pixels)
  except TypeError:
    return morphology.remove_small_objects(mask, max_size=max(0, min_pixels - 1))


def _separate_touching_watershed(
  binary_mask: np.ndarray,
  min_distance_px: int,
) -> np.ndarray:
  if not np.any(binary_mask):
    return np.zeros(binary_mask.shape, dtype=np.int32)
  dist = ndimage.distance_transform_edt(binary_mask)
  # Smooth distance map so irregular organoid contours don't over-split into multiple seeds
  smooth_dist = ndimage.gaussian_filter(dist, sigma=max(1.0, min_distance_px * 0.2))
  size = max(3, int(min_distance_px * 0.9) | 1)
  local_max = (smooth_dist == ndimage.maximum_filter(smooth_dist, size=size)) & binary_mask & (dist > max(2.0, min_distance_px * 0.2))
  markers, n_markers = ndimage.label(local_max)
  if n_markers == 0:
    labels, _ = ndimage.label(binary_mask)
    return labels.astype(np.int32)
  return segmentation.watershed(-smooth_dist, markers, mask=binary_mask).astype(np.int32)


def segment_channel(
  image: np.ndarray,
  well_mask: np.ndarray,
  settings: IdentificationSettings,
  microns_per_pixel: float = 1.0,
) -> SegmentationOutput:
  """Segment objects on one channel and return labeled mask + all intermediate views."""
  h, w = image.shape[:2]
  img_f = image.astype(np.float32)
  if image.dtype == np.uint16:
    img_f = img_f / 256.0  # Normalize 16-bit to 0..255 scale for consistent threshold behavior

  scale = _precision_scale(settings.precision)
  work = _downsample(img_f, scale)
  wmask_s = _downsample(well_mask, scale)
  diam = max(3.0, settings.cell_diameter_px * scale)
  algo = settings.algorithm

  # Estimate background
  bg_sigma = max(12.0, diam * 1.8)
  if settings.background_correction:
    background_s = ndimage.gaussian_filter(work, sigma=bg_sigma)
  else:
    background_s = np.full_like(work, float(np.median(work[wmask_s]) if np.any(wmask_s) else np.median(work)))

  core_mask_full: Optional[np.ndarray] = None
  thresh = max(1.0, float(settings.intensity_threshold))

  if algo == "Fluorescence":
    fg = np.maximum(0.0, work - background_s)
    pre_s = ndimage.gaussian_filter(fg, sigma=max(0.8, diam * 0.12))
    binary_s = (pre_s >= thresh) & wmask_s
    binary_s = _remove_small(binary_s, max(4, int((diam * 0.3) ** 2)))
    binary_s = ndimage.binary_fill_holes(binary_s)

  elif algo == "FL Confluence":
    fg = np.maximum(0.0, work - background_s)
    pre_s = ndimage.gaussian_filter(fg, sigma=max(1.5, diam * 0.25))
    binary_s = (pre_s >= thresh) & wmask_s
    binary_s = morphology.binary_closing(binary_s, morphology.disk(max(2, int(diam * 0.25))))
    binary_s = ndimage.binary_fill_holes(binary_s)

  elif algo == "Brightfield":
    # Bright center surrounded by dark outer edge (User Guide Fig. 58)
    smooth = ndimage.gaussian_filter(work, sigma=max(0.7, diam * 0.1))
    dog_bright = smooth - background_s
    dark_rim = np.maximum(0.0, background_s - smooth)
    # Objects have either strong bright center or surrounding dark edge
    edge_score = ndimage.gaussian_filter(dark_rim, sigma=max(1.0, diam * 0.18))
    pre_s = np.maximum(dog_bright, 0.0) + 0.85 * edge_score
    binary_s = (pre_s >= thresh) & wmask_s
    binary_s = morphology.binary_closing(binary_s, morphology.disk(max(1, int(diam * 0.15))))
    binary_s = ndimage.binary_fill_holes(binary_s)

  elif algo == "Dark Object":
    # Dense dark objects with no bright center (spheroids, embryoid bodies, dense organoids)
    smooth = ndimage.gaussian_filter(work, sigma=max(1.0, diam * 0.12))
    pre_s = np.maximum(0.0, background_s - smooth)
    binary_s = (pre_s >= thresh) & wmask_s
    binary_s = morphology.binary_closing(binary_s, morphology.disk(max(2, int(diam * 0.18))))
    binary_s = ndimage.binary_fill_holes(binary_s)
    core_mask_s = (pre_s >= thresh * 1.45) & binary_s
    core_mask_full = _upsample_labels(core_mask_s.astype(np.int32), (h, w)) > 0

  elif algo == "Texture":
    # Local texture energy + gradient (Celigo Mammosphere / Organoid Texture algorithm)
    win = max(3, int(max(3, diam * 0.35)) | 1)
    local_mean = ndimage.uniform_filter(work, size=win)
    local_sq_mean = ndimage.uniform_filter(work * work, size=win)
    local_std = np.sqrt(np.maximum(0.0, local_sq_mean - local_mean * local_mean))
    grad = np.hypot(ndimage.sobel(work, axis=1), ndimage.sobel(work, axis=0)) * 0.25
    pre_s = local_std + grad
    binary_s = (pre_s >= thresh * 0.55) & wmask_s
    binary_s = morphology.binary_closing(binary_s, morphology.disk(max(2, int(diam * 0.25))))
    binary_s = ndimage.binary_fill_holes(binary_s)
    binary_s = _remove_small(binary_s, max(9, int((diam * 0.35) ** 2)))

  elif algo == "Cellpose AI":
    labels_cp = _try_cellpose(work, diam)
    if labels_cp is not None:
      pre_s = work
      labels_s = labels_cp * wmask_s.astype(np.int32)
      labels_full = _upsample_labels(labels_s, (h, w))
      return SegmentationOutput(
        labels=labels_full,
        binary_mask=labels_full > 0,
        preprocessed=np.clip(_upsample_float(pre_s, (h, w)), 0, 255).astype(np.uint8),
        background=np.clip(_upsample_float(background_s, (h, w)), 0, 255).astype(np.uint8),
        well_mask=well_mask,
      )
    # Fallback cleanly to Organoid Multi-Zone if cellpose is unavailable
    algo = "Organoid Multi-Zone"

  if algo == "Organoid Multi-Zone":
    # Hybrid multi-scale dark absorption + brightfield ring texture + morphological reconstruction
    smooth = ndimage.gaussian_filter(work, sigma=max(1.0, diam * 0.1))
    dark_sig = np.maximum(0.0, background_s - smooth)
    win = max(5, int(max(5, diam * 0.4)) | 1)
    lmean = ndimage.uniform_filter(work, size=win)
    lsq = ndimage.uniform_filter(work * work, size=win)
    lstd = np.sqrt(np.maximum(0.0, lsq - lmean * lmean))
    grad = np.hypot(ndimage.sobel(smooth, axis=1), ndimage.sobel(smooth, axis=0)) * 0.22
    pre_s = dark_sig + 0.85 * lstd + 0.65 * grad

    # Combine adaptive threshold with user's Intensity Threshold
    otsu = float(filters.threshold_otsu(pre_s[wmask_s])) if np.any(wmask_s) else thresh
    eff_thresh = 0.65 * thresh + 0.35 * otsu
    binary_s = (pre_s >= eff_thresh) & wmask_s
    binary_s = morphology.binary_closing(binary_s, morphology.disk(max(2, int(diam * 0.2))))
    binary_s = ndimage.binary_fill_holes(binary_s)
    binary_s = _remove_small(binary_s, max(12, int((diam * 0.4) ** 2)))
    core_mask_s = (dark_sig >= max(12.0, thresh * 1.15)) & binary_s
    core_mask_full = _upsample_labels(core_mask_s.astype(np.int32), (h, w)) > 0

  # Optional Border Dilation (um -> px)
  if settings.dilation_radius_um > 0:
    dil_px = max(1, round((settings.dilation_radius_um / microns_per_pixel) * scale))
    binary_s = morphology.binary_dilation(binary_s, morphology.disk(dil_px)) & wmask_s

  if settings.separate_touching_objects:
    labels_s = _separate_touching_watershed(binary_s, min_distance_px=max(4, int(diam)))
  else:
    labels_s, _ = ndimage.label(binary_s)
    labels_s = labels_s.astype(np.int32)

  labels_full = _upsample_labels(labels_s, (h, w))
  return SegmentationOutput(
    labels=labels_full,
    binary_mask=(labels_full > 0),
    preprocessed=np.clip(_upsample_float(pre_s, (h, w)), 0, 255).astype(np.uint8),
    background=np.clip(_upsample_float(background_s, (h, w)), 0, 255).astype(np.uint8),
    well_mask=well_mask,
    core_mask=core_mask_full,
  )


def _upsample_float(arr_small: np.ndarray, target_shape: Tuple[int, int]) -> np.ndarray:
  if arr_small.shape == target_shape:
    return arr_small
  th, tw = target_shape
  sh, sw = arr_small.shape
  yy = np.clip((np.arange(th) * sh) // th, 0, sh - 1)
  xx = np.clip((np.arange(tw) * sw) // tw, 0, sw - 1)
  return arr_small[yy[:, None], xx[None, :]]


def _try_cellpose(img: np.ndarray, diameter: float) -> Optional[np.ndarray]:
  try:
    from cellpose import models  # type: ignore

    model = models.CellposeModel(gpu=False)
    masks, _, _ = model.eval(img, diameter=diameter, channels=[0, 0])
    return masks.astype(np.int32)
  except Exception:
    return None

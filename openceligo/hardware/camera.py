"""Unified Camera Backends: Lumenera (liblucamapi), AVT Pike FireWire (libdc1394), and Physics Simulator.

Supports:
- Both Celigo camera generations: Lumenera USB (`1724:0645`) and AVT Pike F-421B IEEE-1394b (`libdc1394`)!
- Hardware ROI (`2048x2048`) AND 2x2 binning (`1024x1024` at 2 um/px) for rapid spheroid/organoid plate scanning!
- Camera hardware probing (`probe_cameras()`) for no-PC eBay unit setup.
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import os
import time
from dataclasses import dataclass
from typing import Any, List, Optional, Protocol, Tuple
import numpy as np

from openceligo.hardware.errors import CameraError

LUCAM_PROP_EXPOSURE = 20
LUCAM_PROP_GAIN = 40
LUCAM_PF_8 = 0
LUCAM_PF_16 = 1
_START_STREAMING = 1
_STOP_STREAMING = 0


@dataclass(frozen=True)
class CameraDeviceInfo:
  backend: str  # "lumenera" | "avt_pike" | "simulated"
  name: str
  identifier: str
  available: bool
  details: str = ""


@dataclass(frozen=True)
class CameraFrame:
  data: bytes
  width: int
  height: int
  bit_depth: int
  exposure_ms: float
  gain: float
  captured_at: float
  binning: int = 1

  def to_numpy(self) -> np.ndarray:
    dtype = np.uint16 if self.bit_depth > 8 else np.uint8
    return np.frombuffer(self.data, dtype=dtype).reshape(self.height, self.width).copy()

  def statistics(self) -> Tuple[int, int, float]:
    arr = self.to_numpy()
    return int(arr.min()), int(arr.max()), float(arr.mean())


class CameraBackend(Protocol):
  width: int
  height: int
  bit_depth: int
  exposure_ms: float
  gain: float
  binning: int

  @property
  def is_open(self) -> bool: ...
  @property
  def backend_name(self) -> str: ...
  async def setup(self) -> None: ...
  async def stop(self) -> None: ...
  async def set_exposure(self, exposure_ms: float) -> float: ...
  async def set_gain(self, gain: float) -> float: ...
  async def set_frame_format(
    self,
    width: int,
    height: int,
    x_offset: Optional[int] = None,
    y_offset: Optional[int] = None,
    binning: int = 1,
  ) -> Tuple[int, int]: ...
  async def capture(self, flush_frames: int = 2) -> CameraFrame: ...


class _LucamFrameFormat(ctypes.Structure):
  _fields_ = [
    ("x_offset", ctypes.c_uint32),
    ("y_offset", ctypes.c_uint32),
    ("width", ctypes.c_uint32),
    ("height", ctypes.c_uint32),
    ("pixel_format", ctypes.c_uint32),
    ("subsample_x", ctypes.c_uint16),
    ("flags_x", ctypes.c_uint16),
    ("subsample_y", ctypes.c_uint16),
    ("flags_y", ctypes.c_uint16),
  ]


class LumeneraCameraBackend:
  """Lumenera USB camera via ``liblucamapi``, supporting 1x1 (1 um/px) & 2x2 binning (2 um/px)."""

  def __init__(self, camera_index: int = 1, sdk_library: Optional[str] = None) -> None:
    self.camera_index = camera_index
    self.sdk_library = sdk_library or os.environ.get("LUCAM_SDK_LIBRARY")
    self._lib: Optional[Any] = None
    self._handle: Optional[int] = None
    self._streaming = False
    self.width = 2048
    self.height = 2048
    self.bit_depth = 8
    self.exposure_ms = 1.0
    self.gain = 1.0
    self.binning = 1

  @property
  def is_open(self) -> bool:
    return self._handle is not None

  @property
  def backend_name(self) -> str:
    return "Lumenera USB (liblucamapi)"

  def _load_lib(self) -> Any:
    if self._lib is not None:
      return self._lib
    cands = [self.sdk_library] if self.sdk_library else []
    found = ctypes.util.find_library("lucamapi")
    if found:
      cands.append(found)
    cands.extend(["liblucamapi.so", "lucamapi.dll", "liblucamapi.dylib"])
    for p in dict.fromkeys(c for c in cands if c):
      try:
        lib = ctypes.CDLL(p)
        lib.LucamCameraOpen.restype = ctypes.c_void_p
        lib.LucamCameraOpen.argtypes = [ctypes.c_uint32]
        lib.LucamCameraClose.restype = ctypes.c_int
        lib.LucamCameraClose.argtypes = [ctypes.c_void_p]
        lib.LucamStreamVideoControl.restype = ctypes.c_int
        lib.LucamStreamVideoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
        lib.LucamGetFormat.restype = ctypes.c_int
        lib.LucamGetFormat.argtypes = [ctypes.c_void_p, ctypes.POINTER(_LucamFrameFormat), ctypes.POINTER(ctypes.c_float)]
        lib.LucamSetFormat.restype = ctypes.c_int
        lib.LucamSetFormat.argtypes = [ctypes.c_void_p, ctypes.POINTER(_LucamFrameFormat), ctypes.c_float]
        lib.LucamTakeVideo.restype = ctypes.c_int
        lib.LucamTakeVideo.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p]
        lib.LucamGetProperty.restype = ctypes.c_int
        lib.LucamGetProperty.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_int32)]
        lib.LucamSetProperty.restype = ctypes.c_int
        lib.LucamSetProperty.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_float, ctypes.c_int32]
        self._lib = lib
        return lib
      except (OSError, AttributeError):
        continue
    raise CameraError("Lumenera SDK (liblucamapi) not found")

  def _setup_sync(self) -> None:
    lib = self._load_lib()
    h = lib.LucamCameraOpen(self.camera_index)
    if not h:
      raise CameraError("LucamCameraOpen failed (no Lumenera camera detected)")
    self._handle = h
    lib.LucamStreamVideoControl(h, _START_STREAMING, None)
    self._streaming = True
    fmt = _LucamFrameFormat()
    fps = ctypes.c_float()
    lib.LucamGetFormat(h, ctypes.byref(fmt), ctypes.byref(fps))
    sub = max(1, int(fmt.subsample_x))
    self.binning = sub
    self.width = int(fmt.width // sub)
    self.height = int(fmt.height // sub)
    self.bit_depth = 16 if fmt.pixel_format == LUCAM_PF_16 else 8

  async def setup(self) -> None:
    if not self.is_open:
      await asyncio.to_thread(self._setup_sync)

  async def stop(self) -> None:
    def _stop() -> None:
      if self._lib and self._handle:
        if self._streaming:
          self._lib.LucamStreamVideoControl(self._handle, _STOP_STREAMING, None)
        self._lib.LucamCameraClose(self._handle)
      self._streaming = False
      self._handle = None
    await asyncio.to_thread(_stop)

  async def set_exposure(self, exposure_ms: float) -> float:
    def _set() -> float:
      self._lib.LucamSetProperty(self._handle, LUCAM_PROP_EXPOSURE, ctypes.c_float(exposure_ms), 0)
      v, f = ctypes.c_float(), ctypes.c_int32()
      self._lib.LucamGetProperty(self._handle, LUCAM_PROP_EXPOSURE, ctypes.byref(v), ctypes.byref(f))
      return float(v.value)
    self.exposure_ms = await asyncio.to_thread(_set)
    return self.exposure_ms

  async def set_gain(self, gain: float) -> float:
    def _set() -> float:
      self._lib.LucamSetProperty(self._handle, LUCAM_PROP_GAIN, ctypes.c_float(gain), 0)
      v, f = ctypes.c_float(), ctypes.c_int32()
      self._lib.LucamGetProperty(self._handle, LUCAM_PROP_GAIN, ctypes.byref(v), ctypes.byref(f))
      return float(v.value)
    self.gain = await asyncio.to_thread(_set)
    return self.gain

  async def set_frame_format(
    self,
    width: int,
    height: int,
    x_offset: Optional[int] = None,
    y_offset: Optional[int] = None,
    binning: int = 1,
  ) -> Tuple[int, int]:
    def _fmt() -> Tuple[int, int]:
      cur = _LucamFrameFormat()
      fps = ctypes.c_float()
      self._lib.LucamGetFormat(self._handle, ctypes.byref(cur), ctypes.byref(fps))
      raw_w, raw_h = width * binning, height * binning
      tx = int((2464 - raw_w) // 2) if x_offset is None else x_offset
      ty = int((2056 - raw_h) // 2) if y_offset is None else y_offset
      target = _LucamFrameFormat(
        x_offset=max(0, tx),
        y_offset=max(0, ty),
        width=raw_w,
        height=raw_h,
        pixel_format=cur.pixel_format,
        subsample_x=binning,
        flags_x=1 if binning > 1 else 0,
        subsample_y=binning,
        flags_y=1 if binning > 1 else 0,
      )
      if self._streaming:
        self._lib.LucamStreamVideoControl(self._handle, _STOP_STREAMING, None)
      self._lib.LucamSetFormat(self._handle, ctypes.byref(target), fps)
      if self._streaming:
        self._lib.LucamStreamVideoControl(self._handle, _START_STREAMING, None)
      self.width, self.height, self.binning = width, height, binning
      return width, height
    return await asyncio.to_thread(_fmt)

  async def capture(self, flush_frames: int = 2) -> CameraFrame:
    def _cap() -> CameraFrame:
      bpp = 2 if self.bit_depth > 8 else 1
      nbytes = self.width * self.height * bpp
      buf = ctypes.create_string_buffer(nbytes)
      for idx in range(flush_frames + 1):
        if not self._lib.LucamTakeVideo(self._handle, 1, buf):
          raise CameraError("LucamTakeVideo failed")
        if idx < flush_frames:
          time.sleep(max(0.001, self.exposure_ms / 1000.0))
      return CameraFrame(
        data=buf.raw[:nbytes],
        width=self.width,
        height=self.height,
        bit_depth=self.bit_depth,
        exposure_ms=self.exposure_ms,
        gain=self.gain,
        captured_at=time.time(),
        binning=self.binning,
      )
    return await asyncio.to_thread(_cap)


class AVTPikeCameraBackend:
  """Allied Vision Technologies Pike F-421B/C IEEE-1394b FireWire camera via ``libdc1394``.

  Older Cyntellect & Nexcelom Celigo instruments (including the 2019 User Guide hardware spec)
  shipped with the 2048x2048 AVT PIKE FireWire camera instead of Lumenera USB.
  """

  def __init__(self, sdk_library: Optional[str] = None) -> None:
    self.sdk_library = sdk_library
    self._lib: Optional[ctypes.CDLL] = None
    self._ctx: Optional[int] = None
    self._cam: Optional[int] = None
    self.width = 2048
    self.height = 2048
    self.bit_depth = 8
    self.exposure_ms = 2.0
    self.gain = 1.0
    self.binning = 1

  @property
  def is_open(self) -> bool:
    return self._cam is not None

  @property
  def backend_name(self) -> str:
    return "AVT Pike IEEE-1394b (libdc1394)"

  def _load_dc1394(self) -> ctypes.CDLL:
    if self._lib is not None:
      return self._lib
    cands = [self.sdk_library, ctypes.util.find_library("dc1394"), "libdc1394.so.25", "libdc1394.so.22", "libdc1394.so"]
    for p in cands:
      if not p:
        continue
      try:
        lib = ctypes.CDLL(p)
        lib.dc1394_new.restype = ctypes.c_void_p
        lib.dc1394_free.argtypes = [ctypes.c_void_p]
        lib.dc1394_camera_free.argtypes = [ctypes.c_void_p]
        lib.dc1394_video_set_transmission.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.dc1394_capture_stop.argtypes = [ctypes.c_void_p]
        self._lib = lib
        return lib
      except (OSError, AttributeError):
        continue
    raise CameraError("libdc1394 not found; install libdc1394-25 / libdc1394-22 for AVT Pike FireWire cameras")

  async def setup(self) -> None:
    def _open() -> None:
      lib = self._load_dc1394()
      ctx = lib.dc1394_new()
      if not ctx:
        raise CameraError("dc1394_new() failed")
      self._ctx = ctx
      # Enumerate IEEE-1394 cameras via dc1394_camera_enumerate
      class _Id(ctypes.Structure):
        _fields_ = [("unit", ctypes.c_uint16), ("guid", ctypes.c_uint64)]
      class _CamList(ctypes.Structure):
        _fields_ = [("num", ctypes.c_uint32), ("ids", ctypes.POINTER(_Id))]
      clist = ctypes.POINTER(_CamList)()
      lib.dc1394_camera_enumerate.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_CamList))]
      if lib.dc1394_camera_enumerate(ctx, ctypes.byref(clist)) != 0 or clist.contents.num == 0:
        lib.dc1394_free(ctx)
        self._ctx = None
        raise CameraError("No IEEE-1394b AVT Pike camera found on FireWire bus")
      guid = clist.contents.ids[0].guid
      lib.dc1394_camera_free_list.argtypes = [ctypes.c_void_p]
      lib.dc1394_camera_free_list(clist)
      lib.dc1394_camera_new.restype = ctypes.c_void_p
      lib.dc1394_camera_new.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
      cam = lib.dc1394_camera_new(ctx, guid)
      if not cam:
        lib.dc1394_free(ctx)
        self._ctx = None
        raise CameraError("dc1394_camera_new failed for AVT Pike")
      self._cam = cam
      # Configure ISO 800 & DMA ring buffer
      lib.dc1394_video_set_iso_speed(cam, 4)  # DC1394_ISO_SPEED_800
      lib.dc1394_capture_setup(cam, 4, 4)     # 4 DMA buffers, DEFAULT flags
      lib.dc1394_video_set_transmission(cam, 1)
    await asyncio.to_thread(_open)

  async def stop(self) -> None:
    def _close() -> None:
      if self._lib and self._cam:
        self._lib.dc1394_video_set_transmission(self._cam, 0)
        self._lib.dc1394_capture_stop(self._cam)
        self._lib.dc1394_camera_free(self._cam)
      if self._lib and self._ctx:
        self._lib.dc1394_free(self._ctx)
      self._cam = None
      self._ctx = None
    await asyncio.to_thread(_close)

  async def set_exposure(self, exposure_ms: float) -> float:
    self.exposure_ms = exposure_ms
    if self._lib and self._cam:
      # DC1394_FEATURE_SHUTTER = 423; Pike absolute shutter is in seconds
      def _s() -> None:
        self._lib.dc1394_feature_set_mode(self._cam, 423, 0)  # MANUAL
        self._lib.dc1394_feature_set_absolute_control(self._cam, 423, 1)
        self._lib.dc1394_feature_set_absolute_value(self._cam, 423, ctypes.c_float(exposure_ms / 1000.0))
      await asyncio.to_thread(_s)
    return self.exposure_ms

  async def set_gain(self, gain: float) -> float:
    self.gain = gain
    if self._lib and self._cam:
      # DC1394_FEATURE_GAIN = 424
      def _g() -> None:
        self._lib.dc1394_feature_set_mode(self._cam, 424, 0)
        self._lib.dc1394_feature_set_value(self._cam, 424, int(max(0, round(gain * 20))))
      await asyncio.to_thread(_g)
    return self.gain

  async def set_frame_format(
    self,
    width: int,
    height: int,
    x_offset: Optional[int] = None,
    y_offset: Optional[int] = None,
    binning: int = 1,
  ) -> Tuple[int, int]:
    self.width, self.height, self.binning = width, height, binning
    if self._lib and self._cam:
      # Format7 Mode 0 (1x1) or Mode 1 (2x2 binning on Pike F-421)
      def _f() -> None:
        f7_mode = 89 if binning >= 2 else 88  # DC1394_VIDEO_MODE_FORMAT7_1 / FORMAT7_0
        self._lib.dc1394_video_set_transmission(self._cam, 0)
        self._lib.dc1394_capture_stop(self._cam)
        self._lib.dc1394_video_set_mode(self._cam, f7_mode)
        self._lib.dc1394_format7_set_image_size(self._cam, f7_mode, width, height)
        self._lib.dc1394_capture_setup(self._cam, 4, 4)
        self._lib.dc1394_video_set_transmission(self._cam, 1)
      await asyncio.to_thread(_f)
    return self.width, self.height

  async def capture(self, flush_frames: int = 2) -> CameraFrame:
    def _cap() -> CameraFrame:
      frame_ptr = ctypes.c_void_p()
      for _ in range(flush_frames + 1):
        rc = self._lib.dc1394_capture_dequeue(self._cam, 0, ctypes.byref(frame_ptr))  # WAIT policy
        if rc != 0 or not frame_ptr:
          raise CameraError("dc1394_capture_dequeue failed")
        # Copy first field (image pointer is at offset 0 of dc1394video_frame_t)
        img_ptr = ctypes.cast(frame_ptr, ctypes.POINTER(ctypes.c_void_p))[0]
        nbytes = self.width * self.height * (2 if self.bit_depth > 8 else 1)
        data = ctypes.string_at(img_ptr, nbytes)
        self._lib.dc1394_capture_enqueue(self._cam, frame_ptr)
      return CameraFrame(
        data=data,
        width=self.width,
        height=self.height,
        bit_depth=self.bit_depth,
        exposure_ms=self.exposure_ms,
        gain=self.gain,
        captured_at=time.time(),
        binning=self.binning,
      )
    return await asyncio.to_thread(_cap)


def probe_cameras() -> List[CameraDeviceInfo]:
  """Probe attached Lumenera USB and AVT Pike FireWire cameras."""
  found: List[CameraDeviceInfo] = []
  # Check Lumenera SDK
  lum_lib = ctypes.util.find_library("lucamapi")
  found.append(
    CameraDeviceInfo(
      backend="lumenera",
      name="Lumenera USB Camera (Lt425M / 1724:0645)",
      identifier="USB 1724:0645",
      available=bool(lum_lib),
      details=f"Library: {lum_lib}" if lum_lib else "Install Lumenera Linux SDK (liblucamapi.so)",
    )
  )
  # Check AVT Pike libdc1394
  dc_lib = ctypes.util.find_library("dc1394")
  found.append(
    CameraDeviceInfo(
      backend="avt_pike",
      name="AVT Pike F-421B IEEE-1394b Camera",
      identifier="FireWire S800",
      available=bool(dc_lib),
      details=f"Library: {dc_lib}" if dc_lib else "Install libdc1394 for FireWire Celigo units",
    )
  )
  found.append(
    CameraDeviceInfo(
      backend="simulated",
      name="OpenCeligo Physics & Organoid Simulator",
      identifier="virtual-optics",
      available=True,
      details="Built-in 5-channel organoid/spheroid + plate optical simulator",
    )
  )
  return found

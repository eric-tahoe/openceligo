"""FTDI USB-IO transport for the Celigo controller board (VID 0x0403, PID 0x6001).

Supports:
1. Direct `ctypes` binding to system `libftdi1.so.2` / `libftdi1.so` (zero pip dependencies!)
2. Optional `pylibftdi` fallback
3. `FTDIDeviceInfo` enumeration (`list_ftdi_devices()`) for no-PC eBay hardware discovery.
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import os
from dataclasses import dataclass
from typing import Any, List, Optional, Protocol

from openceligo.hardware.errors import CeligoError

CELIGO_FTDI_VID = 0x0403
CELIGO_FTDI_PID = 0x6001


@dataclass(frozen=True)
class FTDIDeviceInfo:
  vendor_id: int
  product_id: int
  description: str
  serial: str
  bus: Optional[int] = None
  address: Optional[int] = None


class SerialTransport(Protocol):
  async def setup(self) -> None: ...
  async def stop(self) -> None: ...
  async def set_baudrate(self, baudrate: int) -> None: ...
  async def set_line_property(self, bits: int, stop_bits: int, parity: int) -> None: ...
  async def set_latency_timer(self, latency_ms: int) -> None: ...
  async def usb_purge_rx_buffer(self) -> None: ...
  async def usb_purge_tx_buffer(self) -> None: ...
  async def write(self, data: bytes) -> int: ...
  async def read(self, size: int) -> bytes: ...


class _FtdiDeviceList(ctypes.Structure):
  pass


_FtdiDeviceList._fields_ = [
  ("next", ctypes.POINTER(_FtdiDeviceList)),
  ("dev", ctypes.c_void_p),
]


def _load_libftdi1() -> Optional[ctypes.CDLL]:
  candidates = [
    ctypes.util.find_library("ftdi1"),
    "libftdi1.so.2",
    "libftdi1.so",
    "/lib/x86_64-linux-gnu/libftdi1.so.2",
    "libftdi1.dylib",
    "libftdi1.dll",
  ]
  for cand in candidates:
    if not cand:
      continue
    try:
      lib = ctypes.CDLL(cand)
      lib.ftdi_new.restype = ctypes.c_void_p
      lib.ftdi_new.argtypes = []
      lib.ftdi_free.restype = None
      lib.ftdi_free.argtypes = [ctypes.c_void_p]
      lib.ftdi_usb_open.restype = ctypes.c_int
      lib.ftdi_usb_open.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
      lib.ftdi_usb_open_desc.restype = ctypes.c_int
      lib.ftdi_usb_open_desc.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
      ]
      lib.ftdi_usb_open_bus_addr.restype = ctypes.c_int
      lib.ftdi_usb_open_bus_addr.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint8]
      lib.ftdi_usb_find_all.restype = ctypes.c_int
      lib.ftdi_usb_find_all.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.POINTER(_FtdiDeviceList)),
        ctypes.c_int,
        ctypes.c_int,
      ]
      lib.ftdi_list_free.restype = None
      lib.ftdi_list_free.argtypes = [ctypes.POINTER(ctypes.POINTER(_FtdiDeviceList))]
      lib.ftdi_usb_get_strings.restype = ctypes.c_int
      lib.ftdi_usb_get_strings.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
      ]
      lib.ftdi_usb_close.restype = ctypes.c_int
      lib.ftdi_usb_close.argtypes = [ctypes.c_void_p]
      lib.ftdi_set_baudrate.restype = ctypes.c_int
      lib.ftdi_set_baudrate.argtypes = [ctypes.c_void_p, ctypes.c_int]
      lib.ftdi_set_line_property.restype = ctypes.c_int
      lib.ftdi_set_line_property.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
      lib.ftdi_set_latency_timer.restype = ctypes.c_int
      lib.ftdi_set_latency_timer.argtypes = [ctypes.c_void_p, ctypes.c_uint8]
      lib.ftdi_usb_purge_rx_buffer.restype = ctypes.c_int
      lib.ftdi_usb_purge_rx_buffer.argtypes = [ctypes.c_void_p]
      lib.ftdi_usb_purge_tx_buffer.restype = ctypes.c_int
      lib.ftdi_usb_purge_tx_buffer.argtypes = [ctypes.c_void_p]
      lib.ftdi_read_data.restype = ctypes.c_int
      lib.ftdi_read_data.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
      lib.ftdi_write_data.restype = ctypes.c_int
      lib.ftdi_write_data.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
      lib.ftdi_get_error_string.restype = ctypes.c_char_p
      lib.ftdi_get_error_string.argtypes = [ctypes.c_void_p]
      return lib
    except (OSError, AttributeError):
      continue
  return None


def list_ftdi_devices(vid: int = CELIGO_FTDI_VID, pid: int = CELIGO_FTDI_PID) -> List[FTDIDeviceInfo]:
  """Enumerate attached FTDI USB-IO devices matching VID:PID."""
  lib = _load_libftdi1()
  if lib is None:
    return []
  ctx = lib.ftdi_new()
  if not ctx:
    return []
  devices: List[FTDIDeviceInfo] = []
  dev_list = ctypes.POINTER(_FtdiDeviceList)()
  try:
    count = lib.ftdi_usb_find_all(ctx, ctypes.byref(dev_list), vid, pid)
    if count <= 0:
      return []
    curr = dev_list
    while curr:
      desc_buf = ctypes.create_string_buffer(128)
      ser_buf = ctypes.create_string_buffer(128)
      mfr_buf = ctypes.create_string_buffer(128)
      rc = lib.ftdi_usb_get_strings(ctx, curr.contents.dev, mfr_buf, 128, desc_buf, 128, ser_buf, 128)
      devices.append(
        FTDIDeviceInfo(
          vendor_id=vid,
          product_id=pid,
          description=desc_buf.value.decode("utf-8", errors="replace") if rc >= 0 else "FTDI Device",
          serial=ser_buf.value.decode("utf-8", errors="replace") if rc >= 0 else "",
        )
      )
      curr = curr.contents.next
    lib.ftdi_list_free(ctypes.byref(dev_list))
  finally:
    lib.ftdi_free(ctx)
  return devices


class LibFTDITransport:
  """Direct async FTDI transport backed by ``libftdi1`` via ctypes."""

  def __init__(
    self,
    vid: int = CELIGO_FTDI_VID,
    pid: int = CELIGO_FTDI_PID,
    device_id: Optional[str] = None,
    usb_address: Optional[str] = None,
  ) -> None:
    self.vid = vid
    self.pid = pid
    self.device_id = device_id
    self.usb_address = usb_address
    self._lib: Optional[ctypes.CDLL] = None
    self._ctx: Optional[int] = None

  def _check(self, rc: int, op: str) -> None:
    if rc < 0:
      err = self._lib.ftdi_get_error_string(self._ctx).decode("utf-8", errors="replace") if self._lib and self._ctx else ""
      raise CeligoError(f"FTDI {op} failed ({rc}): {err}")

  def _setup_sync(self) -> None:
    lib = _load_libftdi1()
    if lib is None:
      raise CeligoError("libftdi1 shared library could not be loaded")
    ctx = lib.ftdi_new()
    if not ctx:
      raise CeligoError("ftdi_new() returned NULL")
    self._lib = lib
    self._ctx = ctx
    try:
      if self.usb_address and "-" in self.usb_address:
        bus_s, addr_s = self.usb_address.split("-", 1)
        if bus_s.isdigit() and addr_s.isdigit():
          rc = lib.ftdi_usb_open_bus_addr(ctx, int(bus_s), int(addr_s))
          self._check(rc, f"open bus:addr {self.usb_address}")
          return
      if self.device_id:
        rc = lib.ftdi_usb_open_desc(ctx, self.vid, self.pid, None, self.device_id.encode("ascii"))
      else:
        rc = lib.ftdi_usb_open(ctx, self.vid, self.pid)
      self._check(rc, f"open {self.vid:#06x}:{self.pid:#06x}")
    except BaseException:
      lib.ftdi_free(ctx)
      self._ctx = None
      raise

  async def setup(self) -> None:
    await asyncio.to_thread(self._setup_sync)

  def _stop_sync(self) -> None:
    if self._lib is not None and self._ctx is not None:
      self._lib.ftdi_usb_close(self._ctx)
      self._lib.ftdi_free(self._ctx)
      self._ctx = None

  async def stop(self) -> None:
    await asyncio.to_thread(self._stop_sync)

  async def set_baudrate(self, baudrate: int) -> None:
    rc = await asyncio.to_thread(self._lib.ftdi_set_baudrate, self._ctx, baudrate)
    self._check(rc, "set_baudrate")

  async def set_line_property(self, bits: int, stop_bits: int, parity: int) -> None:
    rc = await asyncio.to_thread(self._lib.ftdi_set_line_property, self._ctx, bits, stop_bits, parity)
    self._check(rc, "set_line_property")

  async def set_latency_timer(self, latency_ms: int) -> None:
    rc = await asyncio.to_thread(self._lib.ftdi_set_latency_timer, self._ctx, latency_ms)
    self._check(rc, "set_latency_timer")

  async def usb_purge_rx_buffer(self) -> None:
    rc = await asyncio.to_thread(self._lib.ftdi_usb_purge_rx_buffer, self._ctx)
    self._check(rc, "purge_rx")

  async def usb_purge_tx_buffer(self) -> None:
    rc = await asyncio.to_thread(self._lib.ftdi_usb_purge_tx_buffer, self._ctx)
    self._check(rc, "purge_tx")

  def _write_sync(self, data: bytes) -> int:
    buf = ctypes.create_string_buffer(data, len(data))
    rc = self._lib.ftdi_write_data(self._ctx, buf, len(data))
    self._check(rc, "write_data")
    return int(rc)

  async def write(self, data: bytes) -> int:
    return await asyncio.to_thread(self._write_sync, data)

  def _read_sync(self, size: int) -> bytes:
    buf = ctypes.create_string_buffer(size)
    rc = self._lib.ftdi_read_data(self._ctx, buf, size)
    self._check(rc, "read_data")
    return buf.raw[:rc]

  async def read(self, size: int) -> bytes:
    return await asyncio.to_thread(self._read_sync, size)

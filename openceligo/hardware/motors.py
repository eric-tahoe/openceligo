"""AllMotion EZStepper motor controller, linear axes (Fast + Smooth S-curve), and filter wheels."""

from __future__ import annotations

import asyncio
import contextlib
import math
import struct
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Optional, Tuple

from openceligo.hardware.config import AxisConfig, CeligoConfig, FilterWheelConfig, LinearAxisConfig
from openceligo.hardware.errors import CeligoError
from openceligo.hardware.protocol import complete_cleanup, validate_payload_length

if TYPE_CHECKING:
  from openceligo.hardware.instrument import CeligoInstrument

LinearAxisName = Literal["x", "y", "z"]
StageMotionMode = Literal["Fast", "Smooth"]

_EZ_READY_BIT = 0x20
_EZ_ERROR_MASK = 0x0F

_EZ_MOVE_ABSOLUTE = "A"
_EZ_MOVE_POSITIVE = "P"
_EZ_MOVE_NEGATIVE = "D"
_EZ_HOME = "Z"
_EZ_SET_VELOCITY = "V"
_EZ_SET_ACCELERATION = "L"
_EZ_SET_MOVE_CURRENT = "m"
_EZ_SET_HOLD_CURRENT = "h"
_EZ_SET_POLARITY = "f"
_EZ_SET_POSITIVE_DIRECTION = "F"
_EZ_SET_SPECIAL_MODE = "N"
_EZ_SET_MODE = "n"
_EZ_SET_ENCODER_RATIO = "aE"
_EZ_SET_OVERLOAD_TIMEOUT = "au"
_EZ_SET_COARSE_WINDOW = "aC"
_EZ_SET_FINE_WINDOW = "ac"
_EZ_SET_INTEGRATION_PERIOD = "x"
_EZ_SET_RESPONSE_TIME = "aP"
_EZ_SET_BACKLASH = "K"
_EZ_SET_S_CURVE = "aj"
_EZ_TERMINATE = "T"
_EZ_QUERY_FIRMWARE = "&"
_EZ_QUERY = "?"
_EZ_QUERY_STATUS = "Q"
_EZ_QUERY_ENCODER_POSITION = 8
_EZ_QUERY_FLAGS = 4

_EZ_MODE_ENABLE_LIMITS = 0x02
_EZ_MODE_ENABLE_POSITION_CORRECTION = 0x08
_EZ_MODE_ENABLE_STEP_AND_DIRECTION = 0x20
_EZ_MODE_ENABLE_MOTOR_SLAVE_TO_ENCODER = 0x40

_EZ_SPECIAL_ENCODER_NO_INDEX = 1
_EZ_SPECIAL_ENCODER_WITH_INDEX = 2
_EZ_SPECIAL_ENCODER_WITH_INDEX_ACCURATE = 6

_LIMIT_OPTO_1 = 0x04
_LIMIT_OPTO_2 = 0x08
_LIMIT_ALL = 0x1F
_ETX = "\x03"

_CMD_MOTOR_QUERY = 44
_CMD_MOTOR_QUERY_WITH_LENGTH = 47
_LENGTH_PREFIXED_MIN_FW = (1, 3, 0)
_STX_BYTE = b"\x02"
_ETX_BYTE = b"\x03"


@dataclass(frozen=True)
class _EZResponse:
  ready: bool
  error_code: int
  response_text: str

  @property
  def ok(self) -> bool:
    return self.error_code == 0


def _ez_motor_address(axis_index: int) -> str:
  return str(axis_index) if 0 < axis_index < 10 else chr(48 + axis_index)


def _make_ez_command(axis_index: int, command_tokens: str, execute: bool) -> str:
  return f"/{_ez_motor_address(axis_index)}{command_tokens}{'R' if execute else ''}\r"


def _parse_ez_response(raw: str) -> _EZResponse:
  idx = raw.find("/0")
  if idx >= 0 and idx + 2 < len(raw):
    pos = idx + 2
  else:
    pos = next((i for i, ch in enumerate(raw) if ord(ch) & 0x40), None)
  if pos is None:
    raise CeligoError(f"No EZStepper status byte in reply: {raw!r}")
  status = ord(raw[pos])
  text = raw[pos + 1 :]
  for term in (_ETX, "\r", "\n"):
    cut = text.find(term)
    if cut >= 0:
      text = text[:cut]
  return _EZResponse(bool(status & _EZ_READY_BIT), status & _EZ_ERROR_MASK, text)


def _encode_oem_command(command: str) -> bytes:
  start = command.rfind("/")
  end = command.find("\r", start + 1)
  body = command[start + 1 : end]
  addr, tokens = body[0], body[1:]
  frame = _STX_BYTE + f"{addr}1{tokens}".encode("ascii") + _ETX_BYTE
  csum = 0
  for b in frame:
    csum ^= b
  return frame + bytes([csum])


def _decode_oem_response(pkt: bytes) -> str:
  start = pkt.rfind(_STX_BYTE)
  end = pkt.find(_ETX_BYTE, start + 1)
  if start < 0 or end < 0 or end + 1 >= len(pkt):
    raise CeligoError("Invalid OEM motor response framing")
  csum = 0
  for b in pkt[start : end + 1]:
    csum ^= b
  if pkt[end + 1] != csum:
    raise CeligoError("OEM motor response checksum mismatch")
  return "/" + pkt[start + 1 : end].decode("latin-1")


class MotorController:
  def __init__(self, board: "CeligoInstrument") -> None:
    self._board = board

  @property
  def move_timeout(self) -> float:
    return self._board.move_timeout

  @property
  def _uses_length_prefixed(self) -> bool:
    fw = self._board.controller_firmware_version
    return fw is not None and fw >= _LENGTH_PREFIXED_MIN_FW

  async def send_command(self, command: str) -> str:
    lp = self._uses_length_prefixed
    encoded = _encode_oem_command(command) if lp else command.encode("ascii")
    payload = encoded if lp else encoded + b"\x00"
    opcode = _CMD_MOTOR_QUERY_WITH_LENGTH if lp else _CMD_MOTOR_QUERY
    for attempt in range(5 if lp else 1):
      resp = await self._board.send_command(opcode, payload)
      validate_payload_length(resp, 2, "motor query")
      (ext_status,) = struct.unpack_from(">H", resp, 0)
      if ext_status == 5025 and lp and attempt < 4:
        continue
      if ext_status != 0:
        raise CeligoError(f"Motor status {ext_status} for {command!r}")
      validate_payload_length(resp, 4, "motor query")
      (rlen,) = struct.unpack_from(">H", resp, 2)
      validate_payload_length(resp, 4 + rlen, "motor query")
      raw = resp[4 : 4 + rlen]
      return _decode_oem_response(raw) if lp else raw.decode("latin-1")
    raise CeligoError(f"Motor command failed: {command!r}")


class StepperMotor:
  def __init__(self, controller: MotorController, axis_index: int) -> None:
    self._controller = controller
    self.axis_index = axis_index

  async def send_command(self, tokens: str, execute: bool = True) -> _EZResponse:
    cmd = _make_ez_command(self.axis_index, tokens, execute)
    return _parse_ez_response(await self._controller.send_command(cmd))

  async def request_firmware_version(self) -> Tuple[int, int]:
    resp = await self.send_command(_EZ_QUERY_FIRMWARE, execute=False)
    for tok in resp.response_text.replace(",", " ").split():
      if tok[:1].lower() == "v":
        maj, sep, min_ = tok[1:].partition(".")
        if sep and maj.isdigit() and min_.isdigit():
          return int(maj), int(min_)
    return (7, 16)

  async def request_encoder_ratio(self) -> float:
    resp = await self.send_command(f"{_EZ_QUERY}{_EZ_SET_ENCODER_RATIO}", execute=False)
    return int(resp.response_text) / 1000.0

  async def request_encoder_ticks(self) -> int:
    resp = await self.send_command(f"{_EZ_QUERY}{_EZ_QUERY_ENCODER_POSITION}", execute=False)
    return int(resp.response_text)

  async def wait_until_ready(self, timeout: Optional[float] = None) -> int:
    deadline = time.monotonic() + (timeout or self._controller.move_timeout)
    while time.monotonic() < deadline:
      resp = await self.send_command(_EZ_QUERY_STATUS, execute=False)
      if not resp.ok:
        raise CeligoError(f"Motor {self.axis_index} error {resp.error_code}")
      if resp.ready:
        return await self.request_encoder_ticks()
      await asyncio.sleep(0.01)
    raise TimeoutError(f"Motor {self.axis_index} timeout")

  async def set_mode(self, mode: int) -> None:
    resp = await self.send_command(f"{_EZ_SET_MODE}{mode}")
    if not resp.ok:
      raise CeligoError(f"Motor {self.axis_index} mode error {resp.error_code}")

  async def set_parameter(self, tok: str, val: int) -> None:
    resp = await self.send_command(f"{tok}{val}")
    if not resp.ok:
      raise CeligoError(f"Motor {self.axis_index} param {tok}{val} error {resp.error_code}")

  async def terminate(self) -> None:
    await self.send_command(_EZ_TERMINATE, execute=False)


class Axis:
  def __init__(self, controller: MotorController, name: str, config: AxisConfig) -> None:
    self._controller = controller
    self.name = name
    self.config = config
    self.motor = StepperMotor(controller, config.axis_index)
    self._supports_accurate_index = False
    self._initialized = False
    self._motion_mode: StageMotionMode = "Fast"

  @property
  def axis_index(self) -> int:
    return self.motor.axis_index

  @property
  def is_initialized(self) -> bool:
    return self._initialized

  def set_motion_mode(self, mode: StageMotionMode) -> None:
    self._motion_mode = mode

  def _rate_to_ticks(self, rate: float) -> int:
    return max(1, round(rate))

  def _active_acceleration_ticks(self) -> int:
    if self._motion_mode == "Smooth":
      return self._rate_to_ticks(self.config.moderate_acceleration)
    return self._rate_to_ticks(self.config.max_acceleration)

  def _active_s_curve(self) -> int:
    if not self.config.s_curve_support:
      return 0
    return self.config.moderate_s_acceleration if self._motion_mode == "Smooth" else self.config.max_s_acceleration

  def _motor_mode(self, pos_corr: bool = True) -> int:
    m = 0
    if self.config.mode_enable_limits:
      m |= _EZ_MODE_ENABLE_LIMITS
    if pos_corr and self.config.mode_enable_position_correction:
      m |= _EZ_MODE_ENABLE_POSITION_CORRECTION
    if self.config.mode_enable_step_and_direction:
      m |= _EZ_MODE_ENABLE_STEP_AND_DIRECTION
    if self.config.mode_enable_motor_slave_to_encoder:
      m |= _EZ_MODE_ENABLE_MOTOR_SLAVE_TO_ENCODER
    return m

  async def _initialize(self) -> None:
    fw = await self.motor.request_firmware_version()
    await self.motor.terminate()
    if fw >= (7, 12):
      await self.motor.send_command(f"{_EZ_SET_SPECIAL_MODE}32")
    vel = self._rate_to_ticks(self.config.max_velocity)
    acc = self._active_acceleration_ticks()
    tokens = (
      f"{_EZ_SET_POSITIVE_DIRECTION}{0 if self.config.default_positive_direction else 1}"
      f"{_EZ_SET_POLARITY}{self.config.limit_polarity}"
      f"{_EZ_SET_MOVE_CURRENT}{self.config.moving_current_percentage}"
      f"{_EZ_SET_HOLD_CURRENT}{self.config.holding_current_percentage}"
      f"{_EZ_SET_ENCODER_RATIO}{round(self.config.encoder_to_motor_tick_ratio * 1000)}"
    )
    if self.config.mode_enable_position_correction:
      tokens += (
        f"{_EZ_SET_OVERLOAD_TIMEOUT}{self.config.moving_overload_limit}"
        f"{_EZ_SET_COARSE_WINDOW}{self.config.coarse_position_error_window}"
        f"{_EZ_SET_FINE_WINDOW}{self.config.fine_position_error_window}"
        f"{_EZ_SET_INTEGRATION_PERIOD}{self.config.gain}"
      )
    tokens += f"{_EZ_SET_VELOCITY}{vel}{_EZ_SET_ACCELERATION}{acc}{_EZ_SET_RESPONSE_TIME}{self.config.motor_response_time}"
    resp = await self.motor.send_command(tokens)
    if not resp.ok:
      raise CeligoError(f"Motor {self.axis_index} init failed ({resp.error_code})")
    await self.motor.set_mode(self._motor_mode(pos_corr=False))
    if self.config.s_curve_support:
      await self.motor.set_parameter(_EZ_SET_S_CURVE, self._active_s_curve())
    self._supports_accurate_index = fw >= (7, 16)
    self._initialized = True

  async def request_encoder_ticks(self) -> int:
    return await self.motor.request_encoder_ticks()

  async def request_encoder_ratio(self) -> float:
    return await self.motor.request_encoder_ratio()

  async def request_limit_flags(self) -> int:
    resp = await self.motor.send_command(f"{_EZ_QUERY}{_EZ_QUERY_FLAGS}", execute=False)
    flags = int(resp.response_text) & _LIMIT_ALL
    return (~flags) & _LIMIT_ALL if self.config.limit_polarity == 1 else flags

  async def request_is_negative_limit_active(self) -> bool:
    return bool(await self.request_limit_flags() & _LIMIT_OPTO_1)

  async def request_is_positive_limit_active(self) -> bool:
    return bool(await self.request_limit_flags() & _LIMIT_OPTO_2)

  async def _move_to_ticks_raw(
    self,
    target_ticks: int,
    velocity_ticks: Optional[int] = None,
    tolerance: Optional[int] = None,
  ) -> int:
    vel = velocity_ticks or self._rate_to_ticks(self.config.max_velocity)
    acc = self._active_acceleration_ticks()
    if self.config.s_curve_support:
      await self.motor.set_parameter(_EZ_SET_S_CURVE, self._active_s_curve())
    tmp_hold = min(50, self.config.moving_current_percentage)
    resp = await self.motor.send_command(
      f"{_EZ_SET_HOLD_CURRENT}{tmp_hold}{_EZ_SET_ACCELERATION}{acc}{_EZ_SET_VELOCITY}{vel}{_EZ_MOVE_ABSOLUTE}{target_ticks}"
    )
    if not resp.ok:
      raise CeligoError(f"Motor {self.axis_index} move error {resp.error_code}")
    pos = await self.motor.wait_until_ready()
    await complete_cleanup(self.motor.set_parameter(_EZ_SET_HOLD_CURRENT, self.config.holding_current_percentage))
    if tolerance is not None and abs(pos - target_ticks) > tolerance:
      raise CeligoError(f"Motor {self.axis_index} settled at {pos}, target {target_ticks}")
    return pos

  async def move_to_ticks(
    self,
    target_ticks: int,
    velocity_ticks: Optional[int] = None,
    tolerance: Optional[int] = None,
  ) -> int:
    tol = self.config.fine_position_error_window if tolerance is None else tolerance
    return await self._move_to_ticks_raw(target_ticks, velocity_ticks, tol)


class LinearAxis(Axis):
  config: LinearAxisConfig

  def __init__(self, controller: MotorController, name: LinearAxisName, config: LinearAxisConfig) -> None:
    super().__init__(controller, name, config)
    self._has_position_reference = False

  @property
  def has_position_reference(self) -> bool:
    return self._has_position_reference

  def _rate_to_ticks(self, rate: float) -> int:
    return max(1, round(rate / self.config.mm_per_encoder_tick))

  def mm_to_encoder_ticks(self, position_mm: float) -> int:
    direction = -1.0 if self.config.invert_axis_direction else 1.0
    return round((position_mm * direction + self.config.home_offset) / self.config.mm_per_encoder_tick)

  def encoder_ticks_to_mm(self, ticks: int) -> float:
    direction = -1.0 if self.config.invert_axis_direction else 1.0
    return (ticks * self.config.mm_per_encoder_tick - self.config.home_offset) * direction

  async def request_position(self) -> float:
    return self.encoder_ticks_to_mm(await self.request_encoder_ticks())

  def encoder_bounds(self) -> Tuple[int, int]:
    a = self.mm_to_encoder_ticks(self.config.min_position)
    b = self.mm_to_encoder_ticks(self.config.max_position)
    return min(a, b), max(a, b)

  async def move_to_ticks(
    self,
    target_ticks: int,
    velocity_ticks: Optional[int] = None,
    tolerance: Optional[int] = None,
  ) -> int:
    if not self._has_position_reference:
      raise CeligoError(f"Axis {self.name} must be homed first")
    lo, hi = self.encoder_bounds()
    if not lo <= target_ticks <= hi:
      raise CeligoError(f"Axis {self.name} target {target_ticks} outside {lo}..{hi}")
    return await super().move_to_ticks(target_ticks, velocity_ticks, tolerance)

  async def move_to(self, position_mm: float, velocity_fraction: float = 1.0) -> float:
    lo, hi = sorted((self.config.min_position, self.config.max_position))
    if not lo <= position_mm <= hi:
      raise CeligoError(f"Axis {self.name} target {position_mm:g} mm outside {lo:g}..{hi:g} mm")
    vel = max(1, round(self._rate_to_ticks(self.config.max_velocity) * max(0.05, min(1.0, velocity_fraction))))
    ticks = await self.move_to_ticks(self.mm_to_encoder_ticks(position_mm), velocity_ticks=vel)
    return self.encoder_ticks_to_mm(ticks)

  async def home(self) -> int:
    if not self._initialized:
      await self._initialize()
    self._has_position_reference = False
    max_vel = self._rate_to_ticks(self.config.max_velocity)
    homing_vel = self._rate_to_ticks(self.config.homing_velocity)
    index_vel = self._rate_to_ticks(self.config.index_velocity)
    acc = self._rate_to_ticks(self.config.max_acceleration)
    await self.motor.set_mode(self._motor_mode(pos_corr=False))
    if self.config.s_curve_support:
      await self.motor.set_parameter(_EZ_SET_S_CURVE, 0)
    await self.motor.set_parameter(_EZ_SET_BACKLASH, 0)
    await self.motor.send_command(f"{_EZ_SET_ACCELERATION}{acc}{_EZ_SET_VELOCITY}{homing_vel}{_EZ_MOVE_NEGATIVE}25000")
    await self.motor.wait_until_ready()
    await self.motor.send_command(f"{_EZ_SET_ACCELERATION}{acc}{_EZ_SET_VELOCITY}{homing_vel}{_EZ_MOVE_POSITIVE}{self.config.homing_short_move}")
    await self.motor.wait_until_ready()
    special = _EZ_SPECIAL_ENCODER_NO_INDEX if self.config.home_type.startswith("NormalWithHardstopCheck") else _EZ_SPECIAL_ENCODER_WITH_INDEX
    await self.motor.set_mode(0)
    await self.motor.send_command(
      f"{_EZ_SET_ACCELERATION}{acc}{_EZ_SET_VELOCITY}{index_vel}{_EZ_SET_SPECIAL_MODE}{special}{_EZ_HOME}{self.config.homing_short_move * 2}"
    )
    await self.motor.wait_until_ready()
    await self.motor.set_mode(self._motor_mode())
    await self.motor.set_parameter(_EZ_SET_BACKLASH, self.config.backlash_compensation)
    if self.config.s_curve_support:
      await self.motor.set_parameter(_EZ_SET_S_CURVE, self._active_s_curve())
    settled = await self._move_to_ticks_raw(self.mm_to_encoder_ticks(self.config.min_position), max_vel, self.config.fine_position_error_window)
    self._has_position_reference = True
    return settled

  async def move_relative_to_limit(self, distance_ticks: int, current_pct: Optional[int] = None) -> None:
    cur = current_pct or self.config.loading_current_percentage
    vel = self._rate_to_ticks(self.config.max_velocity)
    acc = self._active_acceleration_ticks()
    tok = _EZ_MOVE_POSITIVE if distance_ticks > 0 else _EZ_MOVE_NEGATIVE
    await self.motor.send_command(
      f"{_EZ_SET_MOVE_CURRENT}{cur}{_EZ_SET_ACCELERATION}{acc}{_EZ_SET_VELOCITY}{vel}{tok}{abs(distance_ticks)}"
    )
    await self.motor.wait_until_ready()


class FilterWheel(Axis):
  config: FilterWheelConfig

  def __init__(self, controller: MotorController, name: str, config: FilterWheelConfig) -> None:
    super().__init__(controller, name, config)
    self._home_ticks: Optional[int] = None

  def _ticks_per_pos(self) -> int:
    return self.config.encoder_ticks_per_revolution // self.config.number_of_filters

  async def home(self) -> int:
    if not self._initialized:
      await self._initialize()
    tpp = self._ticks_per_pos()
    search = round(tpp * 1.2)
    idx_vel = self._rate_to_ticks(self.config.index_velocity)
    acc = self._rate_to_ticks(self.config.max_acceleration)
    await self.motor.set_mode(0)
    await self.motor.send_command(
      f"{_EZ_SET_ACCELERATION}{acc}{_EZ_SET_VELOCITY}{idx_vel}{_EZ_SET_SPECIAL_MODE}{_EZ_SPECIAL_ENCODER_WITH_INDEX}{_EZ_HOME}{search}"
    )
    await self.motor.wait_until_ready()
    await self.motor.set_mode(self._motor_mode())
    target = round(self.config.home_offset)
    hvel = self._rate_to_ticks(self.config.homing_velocity)
    for pos in range(1, self.config.number_of_filters + 1):
      await self._move_to_ticks_raw(target, hvel, None)
      if await self.request_limit_flags() & _LIMIT_OPTO_1:
        self._home_ticks = target
        return target
      target += tpp
    raise CeligoError(f"Opto1 never active during {self.name} homing")

  async def move_to(self, logical_position: int) -> int:
    if self._home_ticks is None:
      raise CeligoError(f"{self.name} must be homed first")
    mapping = {e.logical_number: e.physical_number for e in self.config.filter_map}
    if logical_position not in mapping:
      raise CeligoError(f"Invalid logical filter {logical_position}")
    phys = mapping[logical_position]
    tpp = self._ticks_per_pos()
    canon = self._home_ticks + (phys - 1) * tpp
    curr = await self.request_encoder_ticks()
    revs = math.ceil((curr - canon) / self.config.encoder_ticks_per_revolution - 0.5)
    return await self.move_to_ticks(canon + revs * self.config.encoder_ticks_per_revolution)

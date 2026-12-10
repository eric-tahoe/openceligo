"""Low-level binary wire framing and Fletcher-16 checksum for the Celigo USB-IO controller."""

from __future__ import annotations

import asyncio
import struct
from typing import Awaitable, Tuple

from openceligo.hardware.errors import CeligoError

TX_HEADER_SIZE = 11
RX_HEADER_SIZE = 12
MAX_RESPONSE_PAYLOAD_BYTES = 65535

ACK_OK = 0
ACK_MESSAGES = {
  1: "Invalid command checksum",
  2: "Invalid command",
  3: "Command read failed",
  4: "Command rejected",
  5: "Invalid parameter",
}
ACK_RETRYABLE = frozenset({1, 3})


def fletcher16(data: bytes, byte_count: int) -> Tuple[int, int]:
  """Fletcher-16 checksum: seeds 0xFF/0xFF, folded in 21-byte blocks."""
  s1 = 0xFF
  s2 = 0xFF
  i = 0
  remaining = byte_count
  while remaining > 0:
    block = min(21, remaining)
    remaining -= block
    while block > 0:
      s1 = (s1 + data[i]) & 0xFFFF
      i += 1
      s2 = (s2 + s1) & 0xFFFF
      block -= 1
    s1 = (s1 & 0xFF) + (s1 >> 8)
    s2 = (s2 & 0xFF) + (s2 >> 8)
  s1 = (s1 & 0xFF) + (s1 >> 8)
  s2 = (s2 & 0xFF) + (s2 >> 8)
  return s1 & 0xFF, s2 & 0xFF


def build_command_packet(opcode: int, sequence: int, payload: bytes = b"") -> bytes:
  """Serialize a request packet (11-byte header + payload)."""
  header = bytearray(TX_HEADER_SIZE)
  header[0] = opcode & 0xFF
  struct.pack_into(">i", header, 1, sequence)
  struct.pack_into(">i", header, 5, TX_HEADER_SIZE + len(payload))
  check_a, check_b = fletcher16(header, 9)
  header[9] = check_a
  header[10] = check_b
  return bytes(header) + payload


def build_response_packet(ack: int, opcode: int, sequence: int, payload: bytes = b"") -> bytes:
  """Serialize a response packet (12-byte header + payload)."""
  header = bytearray(RX_HEADER_SIZE)
  header[0] = ack & 0xFF
  header[1] = opcode & 0xFF
  struct.pack_into(">i", header, 2, sequence)
  struct.pack_into(">i", header, 6, len(payload))
  check_a, check_b = fletcher16(header, 10)
  header[10] = check_a
  header[11] = check_b
  return bytes(header) + payload


def validate_payload_length(payload: bytes, required_bytes: int, context: str) -> None:
  if len(payload) < required_bytes:
    raise CeligoError(
      f"Short {context} payload: expected at least {required_bytes} bytes, got {len(payload)}"
    )


async def complete_cleanup(awaitable: Awaitable[None]) -> None:
  """Shield hardware cleanup operations against task cancellation."""
  task = asyncio.ensure_future(awaitable)
  try:
    await asyncio.shield(task)
  except asyncio.CancelledError:
    await task
    raise

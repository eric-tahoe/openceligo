"""Hardware and calibration exceptions for OpenCeligo."""


class CeligoError(RuntimeError):
  """Raised on Celigo controller, motor, galvo, or calibration errors."""

  def __init__(self, message: str, ack: int | None = None) -> None:
    super().__init__(message)
    self.ack = ack


class CameraError(RuntimeError):
  """Raised on camera SDK (Lumenera / AVT Pike / Simulator) errors."""

"""USB HID gadget backend: writes [report id][report] to /dev/hidg0 (created by stick/gadget/ia-gadget.sh)."""

import asyncio
import errno
import os
import time
from pathlib import Path

UDC_STATE = Path("/sys/class/udc/ci_hdrc.0/state")
WRITE_TIMEOUT = 1.0


class UsbHid:
    transport = "usb"

    def __init__(self, path: str = "/dev/hidg0"):
        self.path = path
        self.fd = -1
        self.sent = 0

    async def start(self) -> None:
        self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)

    def _state(self) -> str:
        try:
            return UDC_STATE.read_text().strip()
        except OSError:
            return "unknown"

    def not_ready(self) -> str | None:
        state = self._state()
        if state == "suspended":
            return "phone usb asleep (unlock the phone)"
        if state != "configured":
            return f"phone not connected over USB ({state})"
        return None

    async def send(self, report_id: int, data: bytes) -> None:
        frame = bytes([report_id]) + data
        deadline = time.monotonic() + WRITE_TIMEOUT
        while True:
            try:
                os.write(self.fd, frame)
                self.sent += 1
                return
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise RuntimeError("phone usb asleep (unlock the phone)") from None
                await asyncio.sleep(0.002)
            except OSError as e:
                if e.errno == errno.ESHUTDOWN:
                    raise RuntimeError("phone not connected over USB") from None
                raise

    async def status(self) -> dict:
        return {"udc": self._state(), "sent": self.sent}

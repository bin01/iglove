"""The ESP32 iPhone Agent firmware's command lines (hardware/hid_bridge/hid_bridge.ino `run()`), on any HID sink.

Timings are the firmware's: iOS accelerates the pointer by report speed, so moves go in equal reports at a
constant interval; iOS ignores X/Y in an absolute report that changes a button, so we move, wait, then press.
"""

import asyncio
import math
import time
from typing import Protocol

from . import reports as r

STEP = 10
STEP_MS = 0.008
HOME_REPORTS = 25
ABS_STEP = 245
ABS_MIN_STEP = 64
ABS_MAX_REPORTS = 250
ABS_SETTLE = 0.060
ABS_MOVE_SCALE = 50
CLICK_HOLD = 0.060
KEY_HOLD = 0.030
HOLD_MAX_MS = 60000
TYPE_BUDGET = 4.0
PACE_VERSION = 3


class Sink(Protocol):
    transport: str

    def not_ready(self) -> str | None: ...

    async def send(self, report_id: int, data: bytes) -> None: ...


def pace(dx: int, dy: int, step: int) -> list[tuple[int, int]]:
    """Firmware pace.c: n equal reports, rounding carried so the sum is exact."""
    length = math.hypot(dx, dy)
    n = math.ceil(length / step) if length > 0 else 0

    def upto(total: int, i: int) -> int:
        return round(total * i / n)

    return [(upto(dx, i + 1) - upto(dx, i), upto(dy, i + 1) - upto(dy, i)) for i in range(n)]


class Runner:
    def __init__(self, sink: Sink, pointer: str = "abs"):
        self.sink = sink
        self.pointer = pointer
        self.buttons = 0
        self.x = self.y = 0
        self._hold: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def run(self, line: str) -> str:
        async with self._lock:
            try:
                return await self._run(line.rstrip("\r\n"))
            except (ValueError, IndexError):
                return "err usage"
            except RuntimeError as e:
                return f"err {e}"

    async def _mouse(self, dx: int = 0, dy: int = 0, wheel: int = 0, pan: int = 0) -> None:
        if self.pointer == "abs":
            if dx or dy:
                self.x = max(0, min(r.ABS_FULL, self.x + dx * ABS_MOVE_SCALE))
                self.y = max(0, min(r.ABS_FULL, self.y + dy * ABS_MOVE_SCALE))
            await self.sink.send(r.ABS_MOUSE_ID, r.abs_mouse(self.buttons, self.x, self.y, wheel))
        else:
            await self.sink.send(r.MOUSE_ID, r.mouse(self.buttons, dx, dy, wheel, pan))

    async def _buttons(self, buttons: int) -> None:
        self.buttons = buttons
        await self._mouse()

    async def _move_to(self, x: int, y: int) -> None:
        self.x = max(0, min(r.ABS_FULL, x))
        self.y = max(0, min(r.ABS_FULL, y))
        await self.sink.send(r.ABS_MOUSE_ID, r.abs_mouse(self.buttons, self.x, self.y))

    async def _glide_to(self, x: int, y: int, step: int) -> None:
        step = max(step, ABS_MIN_STEP)
        x = max(0, min(r.ABS_FULL, x))
        y = max(0, min(r.ABS_FULL, y))
        x0, y0 = self.x, self.y
        n = min(max(abs(x - x0), abs(y - y0)) // step + 1, ABS_MAX_REPORTS)
        for i in range(1, n + 1):
            await self._move_to(x0 + (x - x0) * i // n, y0 + (y - y0) * i // n)
            await asyncio.sleep(STEP_MS)

    async def _move_paced(self, dx: int, dy: int, step: int = STEP) -> None:
        for sx, sy in pace(dx, dy, step):
            await self._mouse(sx, sy)
            await asyncio.sleep(STEP_MS)

    def _cancel_hold(self) -> None:
        if self._hold and not self._hold.done():
            self._hold.cancel()
        self._hold = None

    async def _release_later(self, ms: int) -> None:
        await asyncio.sleep(ms / 1000)
        async with self._lock:
            await self._buttons(self.buttons & ~r.BUTTON_LEFT)

    async def _key_combo(self, combo: str) -> bool:
        if combo == "eject":
            await self.sink.send(r.CONSUMER_ID, r.consumer(r.EJECT))
            await asyncio.sleep(0.040)
            await self.sink.send(r.CONSUMER_ID, r.consumer(0))
            return True
        mods, keys = 0, []
        for part in combo.split("+"):
            if part in r.MODIFIERS:
                mods |= r.MODIFIERS[part]
            elif part in r.NAMED_KEYS:
                keys.append(r.NAMED_KEYS[part])
            elif len(part) == 1 and (k := r.char_key(part)):
                mods |= k[0]
                keys.append(k[1])
            else:
                return False
        await self.sink.send(r.KEYBOARD_ID, r.keyboard(mods, tuple(keys)))
        await asyncio.sleep(KEY_HOLD)
        await self.sink.send(r.KEYBOARD_ID, r.keyboard())
        return True

    async def _type(self, text: str) -> str:
        start = time.monotonic()
        total = len(text)
        for i, c in enumerate(text):
            if time.monotonic() - start > TYPE_BUDGET:
                return f"err typed {i} of {total}: budget"
            k = r.char_key(c)
            if k is None:
                continue
            await self.sink.send(r.KEYBOARD_ID, r.keyboard(k[0], (k[1],)))
            await self.sink.send(r.KEYBOARD_ID, r.keyboard())
        return "ok"

    async def _run(self, line: str) -> str:
        cmd, _, arg = line.partition(" ")
        nums = arg.split()

        def num(i: int, default: int) -> int:
            return int(nums[i]) if len(nums) > i else default

        if cmd == "ping":
            return "ok"
        if cmd == "pace":
            return f"ok {PACE_VERSION}"
        if cmd == "pointer":
            if arg in ("abs", "rel"):
                self.pointer = arg
            return f"ok {self.pointer}"
        if err := self.sink.not_ready():
            return f"err {err}"

        if cmd == "reset":
            self._cancel_hold()
            self.buttons = 0
            await self._mouse()
            await self.sink.send(r.KEYBOARD_ID, r.keyboard())
            await self.sink.send(r.CONSUMER_ID, r.consumer(0))
            return "ok"
        if cmd == "home":
            if self.pointer == "abs":
                await self._move_to(0, 0)
                return "ok"
            gap = num(0, 4 if self.sink.transport == "ble" else 2) / 1000
            up = num(1, 10 if self.sink.transport == "ble" else HOME_REPORTS)
            for _ in range(HOME_REPORTS):
                await self._mouse(-127, 0)
                await asyncio.sleep(gap)
            for _ in range(up):
                await self._mouse(0, -127)
                await asyncio.sleep(gap)
            return "ok"
        if cmd == "move":
            await self._move_paced(num(0, 0), num(1, 0), max(1, min(40, num(2, STEP))))
            return "ok"
        if cmd == "abs":
            if self.pointer != "abs":
                return "err unknown command"
            x, y = num(0, 0), num(1, 0)
            if self.buttons & r.BUTTON_LEFT:
                await self._glide_to(x, y, max(ABS_MIN_STEP, min(r.ABS_FULL, num(2, ABS_STEP))))
            else:
                await self._move_to(x, y)
                await asyncio.sleep(ABS_SETTLE)
            return "ok"
        if cmd == "press":
            self._cancel_hold()
            await self._buttons(self.buttons | r.BUTTON_LEFT)
            return "ok"
        if cmd == "press_for":
            ms = num(0, 0)
            if not 1 <= ms <= HOLD_MAX_MS:
                return "err usage: press_for MS (1-60000)"
            self._cancel_hold()
            await self._buttons(self.buttons | r.BUTTON_LEFT)
            self._hold = asyncio.create_task(self._release_later(ms))
            return "ok"
        if cmd == "release":
            self._cancel_hold()
            await self._buttons(self.buttons & ~r.BUTTON_LEFT)
            return "ok"
        if cmd == "click":
            self._cancel_hold()
            await self._buttons(self.buttons | r.BUTTON_LEFT)
            await asyncio.sleep(CLICK_HOLD)
            await self._buttons(self.buttons & ~r.BUTTON_LEFT)
            return "ok"
        if cmd == "button":  # click mouse button N (1-8); 4+ are bound in AssistiveTouch (Home, Spotlight)
            n = num(0, 0)
            if not 1 <= n <= 3 or self.pointer != "abs":
                return "err usage: button N (1-3, abs pointer)"
            self._cancel_hold()
            bit = 1 << (n - 1)
            await self._buttons(self.buttons | bit)
            await asyncio.sleep(CLICK_HOLD)
            await self._buttons(self.buttons & ~bit)
            return "ok"
        if cmd == "flick":
            self._cancel_hold()
            await self._buttons(self.buttons | r.BUTTON_LEFT)
            await self._move_paced(num(0, 0), num(1, 0), max(1, min(40, num(2, STEP))))
            await self._buttons(self.buttons & ~r.BUTTON_LEFT)
            return "ok"
        if cmd == "scroll":
            await self._mouse(wheel=num(0, 0), pan=num(1, 0))
            return "ok"
        if cmd == "type":
            return await self._type(arg)
        if cmd == "key":
            return "ok" if await self._key_combo(arg) else "err unknown key"
        if cmd == "homescreen":
            if self.sink.transport == "ble":
                return "err no Home key over Bluetooth HID: swipe up from the home bar"
            await self.sink.send(r.CONSUMER_ID, r.consumer(r.AC_HOME))
            await asyncio.sleep(0.040)
            await self.sink.send(r.CONSUMER_ID, r.consumer(0))
            return "ok"
        return "err unknown command"

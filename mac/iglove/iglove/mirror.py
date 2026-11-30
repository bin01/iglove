"""iPhone Mirroring backend: drive the phone through macOS's iPhone Mirroring window instead of the stick.

It speaks the stick's interface (act / cmd / status / snap) so everything above it is unchanged, translating the
stick's command lines into cua-driver calls on the iPhone Mirroring window:
  homescreen, key cmd+space   -> View > Home Screen / View > Spotlight menu items (background, no focus taken)
  abs / press / release / click / press_for -> a click or drag at the mapped point (foreground: the window comes
                                 forward briefly and the Mac's pointer moves; background input is ignored)
  key COMBO, type TEXT        -> foreground keys / text
Screenshots are window captures (about 0.06 s); settling is judged on the Mac by comparing thumbnails.
Requires: macOS iPhone Mirroring connected (phone locked), and cua-driver with Accessibility + Screen Recording.
"""

import asyncio
import io
import json
import shutil
import tempfile
import time
from pathlib import Path

from PIL import Image

from .stick import StickError

FULL = 32767
KEYS = {"enter": "return", "esc": "escape", "backspace": "delete", "delete": "forwarddelete", "tab": "tab",
        "space": "space", "up": "up", "down": "down", "left": "left", "right": "right"}
MODS = {"cmd", "ctrl", "alt", "shift", "option"}


def _thumb(jpeg: bytes) -> bytes:
    im = Image.open(io.BytesIO(jpeg))
    im.draft("L", (80, 170))
    return im.convert("L").resize((24, 52), Image.Resampling.BOX).tobytes()


def _differs(a: bytes | None, b: bytes | None, cells: int = 2, delta: int = 12) -> bool:
    if a is None or b is None or len(a) != len(b):
        return a != b
    return sum(1 for x, y in zip(a, b, strict=True) if abs(x - y) > delta) >= cells


class MirrorStick:
    url = "iPhone Mirroring (macOS)"

    def __init__(self, session: str = "iglove-mirror"):
        self.session = session
        self.pid: int | None = None
        self.wid: int | None = None
        self.w, self.h = 618, 1365  # capture pixels (window at 2x)
        self.x = self.y = 0
        self.down: tuple[float, float] | None = None
        self.down_at = 0.0
        self.moved_far = False
        self.last_act_ms = 0
        self.last_bytes = 0
        self.tmp = Path(tempfile.mkdtemp(prefix="iglove-mirror-")) / "frame.jpg"
        self.cua = shutil.which("cua-driver") or "cua-driver"
        self.fast = False

    async def _call(self, tool: str, args: dict) -> dict:
        proc = await asyncio.create_subprocess_exec(
            self.cua, "call", tool, json.dumps({**args, "session": self.session}),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        try:
            data = json.loads(out or b"{}")
        except ValueError:
            data = {"status": "error", "text": out.decode(errors="replace")[:300]}
        if isinstance(data, dict) and data.get("status") == "refused":
            refusal = data.get("refusal")
            why = refusal.get("message") if isinstance(refusal, dict) else data
            raise StickError(f"iPhone Mirroring {tool} refused: {why}")
        if proc.returncode not in (0, None) and not data:
            raise StickError(f"cua-driver {tool} failed: {err.decode(errors='replace')[:300]}")
        return data if isinstance(data, dict) else {}

    async def _window(self) -> tuple[int, int]:
        if self.pid and self.wid:
            return self.pid, self.wid
        data = await self._call("list_windows", {"app": "iPhone Mirroring"})
        wins = [w for w in data.get("windows", []) if w.get("title") == "iPhone Mirroring" and w.get("is_on_screen")]
        if not wins:
            raise StickError("the iPhone Mirroring window isn't open: open the iPhone Mirroring app on the Mac "
                             "and lock the phone")
        self.pid, self.wid = int(wins[0]["pid"]), int(wins[0]["window_id"])
        return self.pid, self.wid

    async def _capture(self) -> bytes:
        pid, wid = await self._window()
        data = await self._call("get_window_state", {
            "pid": pid, "window_id": wid, "include_accessibility_tree": False, "screenshot_format": "jpeg",
            "screenshot_quality": 80, "screenshot_out_file": str(self.tmp)})
        if "screenshot_width" in data:
            self.w, self.h = int(data["screenshot_width"]), int(data["screenshot_height"])
        try:
            return self.tmp.read_bytes()
        except OSError as e:
            self.pid = self.wid = None  # the window may have changed: look it up again next time
            raise StickError(f"couldn't capture the iPhone Mirroring window: {e}") from e

    def _px(self, ax: int, ay: int) -> tuple[float, float]:
        return ax / FULL * (self.w - 1), ay / FULL * (self.h - 1)

    async def _menu(self, item: str) -> None:
        pid, wid = await self._window()
        await self._call("invoke_menu", {"pid": pid, "window_id": wid, "path": ["View", item]})

    async def _click(self, x: float, y: float) -> None:
        pid, wid = await self._window()
        await self._call("click", {"pid": pid, "window_id": wid, "x": x, "y": y, "delivery_mode": "foreground",
                                   "post_action_wait": "none"})

    async def _drag(self, a: tuple[float, float], b: tuple[float, float], ms: int) -> None:
        pid, wid = await self._window()
        await self._call("drag", {"pid": pid, "window_id": wid, "from_x": a[0], "from_y": a[1], "to_x": b[0],
                                  "to_y": b[1], "duration_ms": ms, "steps": 20, "delivery_mode": "foreground"})

    async def _key(self, combo: str) -> None:
        pid, wid = await self._window()
        parts = combo.lower().split("+")
        mods = [("alt" if p == "option" else p) for p in parts if p in MODS]
        keys = [p for p in parts if p not in MODS]
        key = KEYS.get(keys[-1], keys[-1]) if keys else ""
        if not key:
            raise StickError(f"key {combo!r}: no key")
        await self._call("press_key", {"pid": pid, "window_id": wid, "key": key, "modifiers": mods,
                                       "delivery_mode": "foreground", "post_action_wait": "none"})

    async def run(self, line: str) -> str:
        cmd, _, arg = line.strip().partition(" ")
        nums = [int(v) for v in arg.split() if v.lstrip("-").isdigit()]
        if cmd == "abs":
            self.x, self.y = nums[0], nums[1]
            if self.down and abs(self._px(self.x, self.y)[1] - self.down[1]) + abs(
                    self._px(self.x, self.y)[0] - self.down[0]) > 10:
                self.moved_far = True
                self.fast = len(nums) > 2 and nums[2] >= 2000
        elif cmd == "press":
            self.down, self.down_at, self.moved_far, self.fast = self._px(self.x, self.y), time.monotonic(), False, False
        elif cmd == "release":
            if self.down is not None:
                end = self._px(self.x, self.y)
                if self.moved_far:
                    await self._drag(self.down, end, 150 if self.fast else 450)
                else:
                    await self._click(*end)
                self.down = None
        elif cmd == "click" or cmd == "button":
            await self._click(*self._px(self.x, self.y))
        elif cmd == "press_for":
            p = self._px(self.x, self.y)
            await self._drag(p, (p[0] + 0.5, p[1]), max(300, nums[0] if nums else 700))
        elif cmd == "homescreen":
            await self._menu("Home Screen")
        elif cmd == "key":
            if arg.strip().lower() == "cmd+space":
                await self._menu("Spotlight")
            else:
                await self._key(arg.strip())
        elif cmd == "type":
            pid, wid = await self._window()
            await self._call("type_text", {"pid": pid, "window_id": wid, "text": arg, "delivery_mode": "foreground",
                                           "post_action_wait": "none"})
        elif cmd in ("reset", "scroll"):
            pass
        else:
            return f"err unsupported on iPhone Mirroring: {cmd}"
        return "ok"

    # the stick's interface
    async def cmd(self, line: str) -> str:
        reply = await self.run(line)
        if reply.startswith("err"):
            raise StickError(reply[4:])
        return reply

    async def status(self) -> dict:
        try:
            await self._window()
            ready = "ok"
        except StickError as e:
            ready = str(e)
        return {"backend": "mirror", "ready": ready, "udc": "configured", "mirror_clients": 1 if ready == "ok" else 0,
                "frame_age_ms": 0 if ready == "ok" else None}

    async def snap(self) -> tuple[bytes, int]:
        return await self._capture(), 0

    async def act(self, lines: list[str], settle_ms: int, no_change_ms: int, max_ms: int,
                  snap: bool = True) -> tuple[bytes | None, dict, int | None, bytes | None]:
        t0 = time.monotonic()
        base = _thumb(await self._capture()) if lines else None
        for line in lines:
            if line.startswith("sleep "):
                await asyncio.sleep(min(float(line.split()[1]), 30.0))
                continue
            reply = await self.run(line)
            if reply.startswith("err"):
                raise StickError(reply[4:])
        # settle on the Mac: changed once the picture differs from before, settled once it stays put
        t_act = time.monotonic()
        jpeg = await self._capture()
        last, last_change, changed = _thumb(jpeg), time.monotonic(), False
        changed = lines and _differs(last, base)
        while lines:
            now = time.monotonic()
            if changed and now - last_change >= settle_ms / 1000 and now - t_act >= 0.2:
                break
            if not changed and now - t_act >= no_change_ms / 1000:
                break
            if now - t_act >= max_ms / 1000:
                break
            await asyncio.sleep(0.06)
            jpeg = await self._capture()
            th = _thumb(jpeg)
            if _differs(th, last, cells=10):
                last_change = time.monotonic()
            if _differs(th, base):
                changed = True
            last = th
        self.last_act_ms = int((time.monotonic() - t0) * 1000)
        self.last_bytes = len(jpeg)
        return jpeg, await self.status(), 0, None

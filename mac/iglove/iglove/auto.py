"""Auto backend: prefer the stick, fall back to macOS iPhone Mirroring when the stick can't drive the phone.

The stick is faster and leaves the Mac alone; iPhone Mirroring needs no hardware and just works, but takes the Mac's
focus and pointer for each tap. This picks per call:
  - the stick when it answers and is receiving the phone's screen (Screen Mirroring to iGlove is on);
  - otherwise the iPhone Mirroring window, if it's open;
  - otherwise the stick, so the error explains how to fix the stick (and mentions iPhone Mirroring).
While on iPhone Mirroring it looks at the stick again every RECHECK_S and moves back as soon as it's ready.
"""

import asyncio
import time

import httpx

from .mirror import MirrorStick
from .stick import Stick, StickError, StickNotConfigured

RECHECK_S = 20.0
STICK_PROBE_S = 1.5


def _stick_ready(st: dict) -> bool:
    return st.get("udc") in (None, "configured") and st.get("ready") in (None, "ok") \
        and bool(st.get("mirror_clients", 1)) and st.get("frame_age_ms") is not None


class AutoStick:
    def __init__(self, stick: Stick | None = None, mirror: MirrorStick | None = None):
        self.stick = stick or Stick()
        self.mirror = mirror or MirrorStick()
        # with no stick set up there is nothing to prefer: go straight to iPhone Mirroring
        self.current: Stick | MirrorStick = self.stick if getattr(self.stick, "configured", True) else self.mirror
        self.checked = 0.0
        self.switches = 0

    @property
    def url(self) -> str:
        return self.current.url

    @property
    def last_act_ms(self) -> int:
        return getattr(self.current, "last_act_ms", 0)

    @property
    def last_bytes(self) -> int:
        return getattr(self.current, "last_bytes", 0)

    async def _probe_stick(self) -> bool:
        if not getattr(self.stick, "configured", True):
            return False
        try:
            st = await asyncio.wait_for(self.stick.status(), STICK_PROBE_S)
        except (httpx.HTTPError, StickError, TimeoutError, ValueError):
            return False
        return _stick_ready(st)

    async def _mirror_open(self) -> bool:
        self.mirror.pid = self.mirror.wid = None  # look the window up afresh: it may have closed or reopened
        try:
            await self.mirror._window()
        except StickError:
            return False
        return True

    async def _choose(self, force: bool = False) -> Stick | MirrorStick:
        now = time.monotonic()
        if not force and (self.current is self.stick or now - self.checked < RECHECK_S):
            return self.current
        self.checked = now
        configured = getattr(self.stick, "configured", True)
        pick: Stick | MirrorStick = self.stick if configured else self.mirror
        if configured and not await self._probe_stick() and await self._mirror_open():
            pick = self.mirror
        if pick is not self.current:
            self.current, self.switches = pick, self.switches + 1
        return self.current

    async def _fallback(self) -> bool:
        """The stick just failed: move to iPhone Mirroring if its window is open."""
        self.checked = time.monotonic()
        if await self._mirror_open():
            if self.current is not self.mirror:
                self.current, self.switches = self.mirror, self.switches + 1
            return True
        return False

    async def act(self, lines: list[str], settle_ms: int, no_change_ms: int, max_ms: int,
                  snap: bool = True) -> tuple[bytes | None, dict, int | None, bytes | None]:
        cur = await self._choose()
        if cur is self.mirror:
            return await self.mirror.act(lines, settle_ms, no_change_ms, max_ms, snap)
        try:
            out = await self.stick.act(lines, settle_ms, no_change_ms, max_ms, snap)
        except (httpx.ConnectError, StickNotConfigured):
            # never reached the stick: nothing ran, so the whole action can go through iPhone Mirroring
            if await self._fallback():
                return await self.mirror.act(lines, settle_ms, no_change_ms, max_ms, snap)
            raise
        except (httpx.HTTPError, StickError):
            # the commands may have reached the phone: don't repeat them, only look at the screen
            if await self._fallback():
                return await self.mirror.act([], 0, 0, 0, snap)
            raise
        if not _stick_ready(out[1]) and await self._fallback():
            return await self.mirror.act([], 0, 0, 0, snap)  # taps may have landed blind: just look
        return out

    async def cmd(self, line: str) -> str:
        return await (await self._choose()).cmd(line)

    async def snap(self) -> tuple[bytes, int]:
        return await (await self._choose()).snap()

    async def status(self) -> dict:
        if self.current is self.stick:
            try:
                st = await asyncio.wait_for(self.stick.status(), 3)
            except (httpx.HTTPError, TimeoutError, StickError):  # incl. not set up, rejected token
                if await self._fallback():
                    return {**await self.mirror.status(), "auto": True}
                raise
            if not _stick_ready(st) and await self._fallback():
                return {**await self.mirror.status(), "auto": True}
            return {**st, "auto": True}
        return {**await (await self._choose()).status(), "auto": True}

    async def aclose(self) -> None:
        await self.stick.aclose()

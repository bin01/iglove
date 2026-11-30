"""The iPhone as seen through the stick: health, screenshots, actions, and waiting for the screen to settle.

Settling: UxPlay writes a frame only when the screen changes, so the stick's frame age says how long the screen has
been still. After an action we wait until a frame newer than the action has arrived and the screen has then been
still for SETTLE_MS, or until NO_CHANGE_MS passes without any new frame (the action changed nothing visible).
"""

import asyncio
import io
import logging
import time
from dataclasses import dataclass

import httpx
from PIL import Image as PILImage

from . import config, ocr, trace
from .actions import FLICK_STEP, Mapper, Step, Unsupported, key_combo
from .stick import Stick, StickError, StickNotConfigured

log = logging.getLogger("iglove")

SETTLE_MS = 350
NO_CHANGE_MS = 800
MAX_SETTLE_S = 4.0
POLL_S = 0.08
STALE_MS = 3000  # a frame this old may mean a static screen, or a locked one: wiggle the pointer to tell


THUMB_W, THUMB_H = 24, 52  # grayscale cells for "did the screen change?"
CELL_DELTA = 20  # a cell must change by more than this (0-255) to count
MIN_CELLS = 2  # measured: a no-op changes 0-2 cells, all under the pointer; real changes 27-1200
POINTER_CELLS = 2  # ignore this many cells around the pointer before and after (it moves and fades)


def thumb(img: PILImage.Image) -> bytes:
    return img.convert("L").resize((THUMB_W, THUMB_H), PILImage.Resampling.BOX).tobytes()


def screen_changed(before: bytes, after: bytes, pointers: list[tuple[int, int]]) -> bool:
    """Whether two thumbnails differ outside the pointer's neighbourhood (pointers in thumbnail cells)."""
    hot = 0
    for i, (a, b) in enumerate(zip(before, after, strict=True)):
        if abs(a - b) <= CELL_DELTA:
            continue
        x, y = i % THUMB_W, i // THUMB_W
        if any(abs(x - px) <= POINTER_CELLS and abs(y - py) <= POINTER_CELLS for px, py in pointers):
            continue
        hot += 1
        if hot >= MIN_CELLS:
            return True
    return False


class NotReady(RuntimeError):
    """The phone can't be driven right now; the message says what the user has to do."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Shot:
    jpeg: bytes
    width: int
    height: int
    frame_age_ms: int
    text: str = ""  # the screen's text lines with positions (fast OCR), so a model rarely needs another look


LOCKED = ("The iPhone is locked (it shows the passcode screen). Ask the user to unlock it; never enter a "
          "passcode.")
LOCK_SIGNS = ("enter passcode", "passcode", "face id", "face not recognized", "touch id", "swipe up to open",
              "swipe up to unlock", "emergency", "iphone is locked")

ASLEEP = ("The iPhone's screen is off or locked: the mirror stopped updating and the pointer does not wake it. "
          "Ask the user to unlock the phone (never enter a passcode). To keep it awake while docked: Settings > "
          "Display & Brightness > Auto-Lock > Never.")
NO_MIRROR = ("Screen Mirroring is off. On the iPhone: Control Center > Screen Mirroring > iGlove{code}. Or, "
             "without the stick: open iPhone Mirroring on the Mac and lock the phone (backend auto or mirror).")


def no_mirror_message() -> str:
    code = config.airplay_code()
    return NO_MIRROR.format(code=f" (code {code})" if code else "")


def readiness(st: dict) -> tuple[str, str] | None:
    """(code, message) when the stick's status says the phone can't be driven, else None."""
    if st.get("udc") == "suspended":  # the iPhone suspends its USB port when it locks or the screen goes off
        return ("asleep", ASLEEP)
    if st.get("udc") not in (None, "configured"):
        return ("not_plugged", (f"The stick is not connected to the iPhone over USB (USB state: {st.get('udc')}). "
                                "Plug it into the iPhone with the USB-C adapter and turn on AssistiveTouch."))
    if st.get("ready") not in (None, "ok"):
        if st.get("backend") == "mirror":
            return ("no_mirror_window", f"iPhone Mirroring isn't ready: {st['ready']}.")
        return ("not_ready", f"The stick is not ready: {st['ready']}.")
    if st.get("mirror_clients") == 0 or st.get("frame_age_ms") is None:
        return ("no_mirror", no_mirror_message())
    return None


class Device:
    def __init__(self, stick: Stick | None = None):
        self.stick = stick or Stick()
        self.mapper: Mapper | None = None
        self.transport = "usb"
        self.last_thumb: bytes | None = None
        self.last_jpeg: bytes | None = None
        self.snap = True  # fetch the frame after each action; off for replays and screenshot=False callers
        self.quick = False  # replays: short settle, the replay verifies labels and values and retries instead
        self.last_shot: Shot | None = None
        self.spotlight_left_open = False
        self.last_action = ""

    # health
    async def status(self) -> dict:
        try:
            st = await self.stick.status()
        except httpx.HTTPError as e:
            raise NotReady("stick_unreachable", f"Can't reach the stick at {self.stick.url} ({type(e).__name__}). "
                           "Is it powered (plugged into the iPhone) and on Wi-Fi?") from e
        except StickNotConfigured as e:
            raise NotReady("no_stick", str(e)) from e
        except StickError as e:
            raise NotReady("stick_auth", str(e)) from e
        self.transport = st.get("backend", "usb")
        return st

    async def health(self) -> dict:
        try:
            st = await self.status()
        except NotReady as e:
            return {"ok": False, "code": e.code, "message": str(e)}
        bad = readiness(st)
        out = {"ok": bad is None, "frame_age_ms": st.get("frame_age_ms"), "usb": st.get("udc"),
               "mirroring": bool(st.get("mirror_clients", 1)), "transport": self.transport}
        if bad:
            out.update(code=bad[0], message=bad[1])
        return out

    async def require_ready(self) -> dict:
        st = await self.status()
        if bad := readiness(st):
            raise NotReady(*bad)
        return st

    # screen
    async def _frame_age(self) -> int | None:
        return (await self.stick.status()).get("frame_age_ms")

    async def ensure_awake(self, age_ms: int | None) -> None:
        """A stale frame is either a still screen or a sleeping one. Moving the pointer redraws it on a live
        screen, so no new frame after a small move means the phone is asleep or locked."""
        if age_ms is None or age_ms < STALE_MS:
            return
        x, y = (self.mapper.cursor if self.mapper else (0, 0))
        m = self.mapper or Mapper(589, 1280, self.transport)
        ax, ay = m.to_abs(x, y)
        for dx in (300, -300):
            await self.stick.cmd(f"abs {min(max(ax + dx, 0), 32767)} {ay}")
            await asyncio.sleep(0.05)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 1.2:
            await asyncio.sleep(0.15)
            age = await self._frame_age()
            if age is not None and age < (time.monotonic() - t0) * 1000 + 50:
                return
        raise NotReady("asleep", ASLEEP)

    def _process(self, jpeg: bytes, age: int | None) -> Shot:
        with trace.span("frame.process", "frame", bytes=len(jpeg)):
            return self._process_inner(jpeg, age)

    def _process_inner(self, jpeg: bytes, age: int | None) -> Shot:
        img = PILImage.open(io.BytesIO(jpeg)).convert("RGB")
        if img.height > config.SHOT_HEIGHT:
            w = round(img.width * config.SHOT_HEIGHT / img.height)
            img = img.resize((w, config.SHOT_HEIGHT), PILImage.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, "JPEG", quality=82)
            jpeg = out.getvalue()
        cursor = self.mapper.cursor if self.mapper else (img.width // 2, img.height // 2)
        self.mapper = Mapper(img.width, img.height, self.transport, cursor)
        self.last_thumb = thumb(img)
        self.last_jpeg = jpeg
        text = ""
        if ocr.available():
            with trace.span("ocr.fast", "ocr") as at:
                boxes = [b for b in ocr.recognize(jpeg, accurate=False) if b.y > 80][:80]  # skip the status bar
                at["boxes"] = len(boxes)
            text = ocr.as_lines(boxes)
        self.last_shot = Shot(jpeg, img.width, img.height, age or 0, text)
        return self.last_shot

    async def _stick_act(self, lines: list[str], settle_ms: int, no_change_ms: int, max_ms: int,
                         snap: bool = True) -> tuple[bytes | None, int | None, bytes | None]:
        """One request: run lines on the stick, settle there, get (frame or None, age, stick thumbnail)."""
        t_wall, t0 = time.time(), time.perf_counter()
        try:
            jpeg, st, age, sthumb = await self.stick.act(lines, settle_ms, no_change_ms, max_ms, snap)
            total = time.perf_counter() - t0
            act_s = getattr(self.stick, "last_act_ms", 0) / 1000
            trace.record("stick.act", "stick", t_wall, min(act_s, total), act_ms=int(act_s * 1000),
                         lines=len(lines), snap=snap)
            trace.record("network", "network", t_wall + min(act_s, total), max(0.0, total - act_s),
                         bytes=getattr(self.stick, "last_bytes", 0))
        except httpx.HTTPError as e:
            raise NotReady("stick_unreachable", f"Can't reach the stick at {self.stick.url} ({type(e).__name__}). "
                           "Is it powered (plugged into the iPhone) and on Wi-Fi?") from e
        except StickError:
            if bad := readiness(await self.status()):
                raise NotReady(*bad) from None
            raise
        self.transport = st.get("backend", self.transport)
        bad = readiness(st)
        if (bad and bad[0] == "no_mirror") or (snap and jpeg is None and not bad):
            # Frame files rotate every ~0.4 s at 10 fps and a read can race the rotation: look once more.
            await asyncio.sleep(0.3)
            jpeg2, st, age2, sthumb2 = await self.stick.act([], 0, 0, 0, snap)
            bad = readiness(st)
            jpeg, age, sthumb = (jpeg2, age2, sthumb2) if (jpeg2 is not None or not snap) else (jpeg, age, sthumb)
        if bad:
            raise NotReady(*bad)
        if snap and jpeg is None:
            raise NotReady("no_mirror", no_mirror_message())
        return jpeg, age, sthumb

    @property
    def fast(self) -> bool:
        return hasattr(self.stick, "act")

    async def screenshot(self) -> Shot:
        if self.fast:
            jpeg, age, sthumb = await self._stick_act([], 0, 0, 0)
            if age is not None and age >= STALE_MS:
                await self.ensure_awake(age)
                jpeg, age, sthumb = await self._stick_act([], 0, 0, 0)
            assert jpeg is not None
            shot = self._process(jpeg, age)
            self.last_thumb = sthumb or self.last_thumb
            return shot
        st = await self.require_ready()
        await self.ensure_awake(st.get("frame_age_ms"))
        jpeg, age = await self.stick.snap()
        return self._process(jpeg, age)

    async def _exec(self, steps: list[Step], settle_ms: int = SETTLE_MS, no_change_ms: int = NO_CHANGE_MS,
                    max_ms: int = int(MAX_SETTLE_S * 1000)) -> tuple[bool, Shot | None]:
        """Run steps, wait for the screen to settle, return (changed, screenshot; None when self.snap is off)."""
        before, pointer = self.last_thumb, self._pointer_cell()
        shot: Shot | None = None
        if self.quick:
            settle_ms, no_change_ms = min(settle_ms, 150), min(no_change_ms, 450)
        if self.fast:
            lines = [f"sleep {s[1]}" if isinstance(s, tuple) else s for s in steps]
            jpeg, age, sthumb = await self._stick_act(lines, settle_ms, no_change_ms, max_ms, self.snap)
            if jpeg is not None:
                shot = self._process(jpeg, age)
            else:
                self.last_jpeg = None  # not fetched: read_text fetches a fresh frame
            self.last_thumb = sthumb or self.last_thumb  # the stick's thumbnails: compare like with like
        else:
            await self._run(steps)
            await self.settle(time.monotonic())
            shot = await self.screenshot()
        changed = before is None or screen_changed(before, self.last_thumb or b"", [pointer, self._pointer_cell()])
        return changed, shot

    async def check_unlocked(self) -> None:
        """Fail fast on the lock screen instead of letting an agent spend turns discovering it."""
        await self.screenshot()
        labels = " ".join(ocr._norm(b.text) for b in await self.read_text(accurate=False))
        if sum(1 for k in LOCK_SIGNS if k in labels) >= 2 or any(k in labels for k in ("enter passcode", "face not recognized")):
            raise NotReady("locked", LOCKED)

    async def read_text(self, accurate: bool = True) -> list[ocr.TextBox]:
        """Text on the latest screenshot (taken now if there is none)."""
        if self.last_jpeg is None:
            await self.screenshot()
        assert self.last_jpeg
        with trace.span("ocr.accurate" if accurate else "ocr.fast", "ocr") as at:
            boxes = await asyncio.to_thread(ocr.recognize, self.last_jpeg, accurate)
            at["boxes"] = len(boxes)
        return boxes

    def _pointer_cell(self) -> tuple[int, int]:
        m = self.mapper
        if not m:
            return (-99, -99)
        return (int(m.cursor[0] * THUMB_W / m.width), int(m.cursor[1] * THUMB_H / m.height))

    async def settle(self, since: float) -> bool:
        """Wait for the screen to settle after an action that ended at monotonic time `since`.
        Returns whether the screen changed."""
        changed = False
        while True:
            elapsed = time.monotonic() - since
            age = await self._frame_age()
            if age is not None and age / 1000 < elapsed - 0.03:
                changed = True
            if changed and age is not None and age >= SETTLE_MS:
                return True
            if not changed and elapsed * 1000 >= NO_CHANGE_MS:
                return False
            if elapsed >= MAX_SETTLE_S:
                return changed
            await asyncio.sleep(POLL_S)

    # actions
    async def _run(self, steps: list[Step]) -> None:
        for s in steps:
            if isinstance(s, tuple):
                await asyncio.sleep(s[1])
            else:
                await self.stick.cmd(s)

    async def _mapper(self) -> Mapper:
        if self.mapper is None:
            await self.screenshot()
        assert self.mapper
        return self.mapper

    async def act(self, action: str, a: dict, snap: bool = True) -> tuple[str, bool, Shot | None]:
        """Do one action; returns (what happened, whether the screen changed, the screen afterwards or None)."""
        self.snap = snap
        try:
            return await self._act(action, a)
        finally:
            self.snap = True

    async def _act(self, action: str, a: dict) -> tuple[str, bool, Shot | None]:
        if action != "spotlight":
            self.spotlight_left_open = False  # anything else (a tap, a key, home) may have closed it
        try:
            return await self._act_inner(action, a)
        finally:
            self.last_action = action

    async def _act_inner(self, action: str, a: dict) -> tuple[str, bool, Shot | None]:
        if not self.fast:
            await self.require_ready()
        m = await self._mapper()
        if action == "wait":
            secs = max(0.0, min(30.0, float(a.get("seconds", 1))))
            changed, shot = await self._exec([("sleep", secs)])
            return "ok", changed, shot
        if action == "go_home":
            return await self.go_home()
        if action == "open_app":
            return await self.open_app(str(a["name"]))
        if action == "go_back":
            return await self.go_back()
        if action == "spotlight":
            return await self.spotlight(str(a["query"]), bool(a.get("open", True)))
        if action == "tap_text":
            return await self.tap_text(str(a["text"]), int(a.get("nth", 0)))
        if action == "settings_page":
            return await self.settings_page(str(a["page"]))
        if action == "phone_info":
            return await self.phone_info()
        if action == "tap_batch":
            return await self.tap_batch(list(a["taps"]))
        changed, shot = await self._exec(self.steps_for(m, action, a))
        return ("ok" if changed else "ok, but the screen did not change"), changed, shot

    def steps_for(self, m: Mapper, action: str, a: dict) -> list[Step]:
        xy = [a["x"], a["y"]] if "x" in a else None
        if action == "tap":
            return m.steps("left_click", {"coordinate": xy})
        if action == "double_tap":
            return m.steps("double_click", {"coordinate": xy})
        if action == "long_press":
            ms = int(a.get("ms", 700))
            return [*m.steps("mouse_move", {"coordinate": xy})[:1], f"press_for {ms}", ("sleep", ms / 1000 + 0.1)]
        if action == "swipe":
            steps = m.steps("left_click_drag", {"start_coordinate": [a["x1"], a["y1"]], "coordinate": [a["x2"], a["y2"]]})
            if a.get("fast"):
                steps = [s.replace(" 245", f" {FLICK_STEP}") if isinstance(s, str) else s for s in steps]
            return steps
        if action == "scroll":
            amount = max(1, min(8, int(a.get("amount", 3))))
            return m.steps("scroll", {"coordinate": xy, "scroll_direction": a.get("direction", "down"),
                                      "scroll_amount": amount})
        if action == "type_text":
            text = str(a["text"])
            bad = sorted({c for c in text if c != "\n" and not (" " <= c <= "~")})
            if bad:
                raise Unsupported(f"type_text can only type US-keyboard ASCII; these characters can't be typed: "
                                  f"{''.join(bad)!r}")
            return m.steps("type", {"text": text})
        if action == "press_key":
            return [f"key {key_combo(str(a['combo']))}"]
        raise Unsupported(f"unknown action {action!r}")

    async def go_home(self) -> tuple[str, bool, Shot | None]:
        """Swipe up from the bottom edge (measured: the consumer Home key and cmd+h do nothing on iOS 26+).
        One swipe; if it only closed a sheet or Control Center, the caller can call it again."""
        m = await self._mapper()
        if self.transport == "mirror":  # iPhone Mirroring has a Home Screen menu command: reliable, no gesture
            changed, shot = await self._exec(["homescreen"])
            self.last_action = "go_home"
            return ("ok" if changed else "already on the Home Screen"), changed, shot
        bottom, mid = (m.width / 2, m.height - 1), (m.width / 2, m.height * 0.5)
        changed, shot = await self._exec([*m._drag(bottom, mid, FLICK_STEP)])
        self.last_action = "go_home"
        return ("ok" if changed else "already on the Home Screen (swipe up changed nothing)"), changed, shot

    async def go_back(self) -> tuple[str, bool, Shot | None]:
        """The system back gesture: a slow drag from the left edge. Measured: it works most of the time, a fast
        flick never does, so try twice."""
        m = await self._mapper()
        shot = None
        for _ in range(2):
            changed, shot = await self._exec(m.steps("left_click_drag", {"start_coordinate": [0, m.height * 0.45],
                                                                          "coordinate": [m.width * 0.7, m.height * 0.45]}))
            if changed:
                return "ok", True, shot
        return ("the back gesture did not change the screen: tap the app's Back button (usually top left) "
                "instead"), False, shot

    async def open_app(self, name: str) -> tuple[str, bool, Shot | None]:
        """Spotlight (cmd+space) the name and open the top hit; from the Home Screen if that didn't work."""
        if not name.isascii():
            raise Unsupported("open_app needs an ASCII app name")
        _, _changed, shot = await self.spotlight(name, True)
        return f"opened the top search result for {name!r}; check it is the right app", True, shot

    async def tap_text(self, text: str, nth: int = 0) -> tuple[str, bool, Shot | None]:
        """Tap the on-screen text matching `text` (exact label first, then prefix, then substring)."""
        if not ocr.available():
            raise Unsupported("tap_text needs macOS text recognition (pyobjc Vision)")
        m = await self._mapper()
        matches = ocr.find_tappable(await self.read_text(accurate=False), text)
        if len(matches) <= nth:
            matches = ocr.find_tappable(await self.read_text(accurate=True), text)
        tries = 4 if self.quick else 0  # a short settle may have looked before the screen finished changing
        while len(matches) <= nth and tries:
            tries -= 1
            await asyncio.sleep(0.25)
            await self.screenshot()
            matches = ocr.find_tappable(await self.read_text(accurate=True), text)
        if len(matches) <= nth:
            seen = ", ".join(sorted({b.text for b in await self.read_text(accurate=False)})[:40])
            raise Unsupported(f"no text matching {text!r} on screen. Visible: {seen}")
        box = matches[nth]
        changed, shot = await self._exec(m.steps("left_click", {"coordinate": list(box.center)}))
        where = f"tapped {box.text!r} at {box.center}"
        return (where if changed else f"{where}, but the screen did not change"), changed, shot

    async def settings_page(self, page: str) -> tuple[str, bool, Shot | None]:
        """Open a Settings page by name. Settings resumes wherever it was left, and Spotlight's top hit for a page
        name can be another app (measured: "Wi-Fi" opens a third-party "Wi-Fi Toolkit"), so: open Settings, back
        out until its search bar shows at the bottom (main page or search mode), search, tap the result, and
        check the page title."""
        if not page.isascii():
            raise Unsupported("settings_page needs an ASCII page name")
        # Fast path (~2 s): Spotlight's top hit is often the page itself ("Battery Health", "About"). Check the
        # title and that we're in Settings, not another app that matched the name.
        _, _, shot = await self.spotlight(page, True)
        if self.last_jpeg is None:
            await self.screenshot()
        boxes = await self.read_text(accurate=True)
        top = [b for b in boxes if b.y < 200]
        # the Spotlight field also shows the page name at the top: only a title with the keyboard gone counts
        if any(ocr._norm(b.text) == ocr._norm(page) for b in top) and not self._keyboard_up(boxes):
            return f"opened Settings > {page} (Spotlight)", True, self.last_shot or shot
        await self.open_app("Settings")
        bar = None
        for _ in range(6):
            boxes = await self.read_text(accurate=True)
            # at the bottom, or just above the keyboard (y ~750) when Settings was left in search mode
            bars = [b for b in boxes if b.y > 600 and (ocr._norm(b.text).startswith("q ")
                                                        or ocr._norm(b.text) == "search")]
            if bars:
                bar = bars[0]
                break
            await self.go_back()
        if bar is None:
            raise Unsupported("couldn't find the Settings search bar")
        m = await self._mapper()
        await self._exec([*m.steps("left_click", {"coordinate": list(bar.center)}), ("sleep", 0.3),
                          "key cmd+a", *m.steps("type", {"text": page}), ("sleep", 0.7)])
        results = [b for b in await self.read_text(accurate=True) if 80 < b.y < 760]
        hits = ocr.find_tappable(results, page) or [b for b in results if ocr._norm(b.text) == ocr._norm(page)]
        if not hits:
            raise Unsupported(f"Settings search found no {page!r}. Results: {', '.join(b.text for b in results[:20])}")
        shot = None
        for _ in range(2):  # the first tap can only dismiss the keyboard
            _, shot = await self._exec(m.steps("left_click", {"coordinate": list(hits[0].center)}))
            top = [b for b in await self.read_text(accurate=True) if b.y < 200]
            if any(ocr._norm(page) in ocr._norm(b.text) for b in top) and not any(
                    b.y > 600 for b in await self.read_text(accurate=False) if ocr._norm(b.text).startswith("q ")):
                return f"opened Settings > {hits[0].text}", True, shot
        return f"tapped the {hits[0].text!r} result; check the screen shows that page", True, shot

    async def phone_info(self) -> tuple[str, bool, Shot | None]:
        """Run the "iglove-show" shortcut (Spotlight) and read what it shows: battery level, Wi-Fi network name,
        iOS version and model. About 1.5 s; nothing leaves the phone except through the mirror."""
        import json
        import re

        _, _, shot = await self.spotlight("iglove-show", True)
        values: dict[str, str] = {}
        for _ in range(6):
            lines = " ".join(b.text for b in await self.read_text(accurate=True))
            m = re.search(r"IGLOVE\s+(.*?)\s+END", lines)
            if m:
                values = dict(re.findall(r"(\w+)=(\S+)", m.group(1)))
                break
            await asyncio.sleep(0.3)
            await self.screenshot()
        await self.dismiss_result_card()
        if not values:
            raise Unsupported("the iglove-show shortcut didn't show its values: is it installed on the phone?")
        names = {"battery": "battery_level_percent", "wifi": "wifi_network", "ios": "ios_version", "model": "model"}
        return json.dumps({names.get(k, k): v for k, v in values.items()}), True, shot

    async def dismiss_result_card(self) -> bool:
        """Remove the iglove-show result card. Escape doesn't close it, and while it's up cmd+space does nothing
        (measured: a leftover card made every later Spotlight fail). It's a banner: swipe it up at normal speed
        (measured through the stick: a fast flick on the card does nothing, a normal drag clears it)."""
        m = await self._mapper()
        for _ in range(3):
            await self.screenshot()
            cards = [b for b in await self.read_text(accurate=False) if "IGLOVE" in b.text.upper()]
            if not cards:
                return True
            x, y = cards[0].center
            await self._exec(m._drag((x, y), (x, 5)))
        log.warning("the iglove-show result card is still on screen after 3 swipes")
        return False

    async def tap_batch(self, taps: list[dict]) -> tuple[str, bool, Shot | None]:
        """Several taps on one screen that stays put (a keypad), sent in one request: labels are located with a
        single text recognition pass, coordinates are used as recorded."""
        m = await self._mapper()
        boxes = None
        steps: list[Step] = []
        for t in taps:
            if "text" in t:
                if boxes is None:
                    if self.last_jpeg is None:
                        await self.screenshot()
                    boxes = await self.read_text(accurate=True)
                matches = ocr.find_tappable(boxes, str(t["text"]))
                nth = int(t.get("nth", 0))
                if len(matches) <= nth:
                    raise Unsupported(f"no text matching {t['text']!r} on screen for a batched tap")
                xy = list(matches[nth].center)
            else:
                xy = [t["x"], t["y"]]
            steps += [*m.steps("left_click", {"coordinate": xy}), ("sleep", 0.12)]
        changed, shot = await self._exec(steps)
        return f"tapped {len(taps)} times", changed, shot

    async def spotlight(self, query: str, open_top: bool = True) -> tuple[str, bool, Shot | None]:
        """Spotlight search (cmd+space): jumps to apps, Settings pages ("Battery Health"), web addresses, and
        shows calculations inline. open_top=False leaves the results on screen to read or tap."""
        if not query.isascii():
            raise Unsupported("spotlight needs an ASCII query")
        m = await self._mapper()
        # Never type blind: if cmd+space didn't open Spotlight (e.g. an app's own search field has focus), the
        # text and Return would go into whatever is focused. Look for Spotlight's field first.
        if not await self._open_spotlight():
            # e.g. the first swipe only dismissed a keyboard: go Home once more and try again
            self.last_action = ""
            if not await self._open_spotlight():
                raise Unsupported("Spotlight didn't open (cmd+space did nothing); nothing was typed")
        _changed, shot = await self._exec(["key cmd+a", *m.steps("type", {"text": query})])
        if open_top:
            # Enter before Spotlight has results opens nothing (measured through the stick: a fixed 0.3 s pause
            # wasn't enough). Wait until a result row mentions the query, then Enter; if Spotlight is still up
            # afterwards, Enter once more.
            await self._wait_spotlight_results(query)
            _changed, shot = await self._exec(["key enter"])
            boxes = await self.read_text(accurate=False)
            if self._keyboard_up(boxes) and any(ocr._norm(query) in ocr._norm(b.text) for b in boxes if b.y < 200):
                await self._wait_spotlight_results(query)
                _changed, shot = await self._exec(["key enter"])
        return (f"opened the top Spotlight result for {query!r}; check it is the right one" if open_top
                else f"Spotlight results for {query!r} are on screen"), True, shot

    SPOTLIGHT_LABELS = ("search in app", "ask siri", "search or ask", "show results", "siri suggestions")

    @staticmethod
    def _keyboard_up(boxes: list[ocr.TextBox]) -> bool:
        """The on-screen keyboard is showing: its letter keys in the lower half of the screen, read either one by
        one (accurate OCR) or as rows like "Q W E R T Y U" (fast OCR)."""
        h = max((b.y + b.h for b in boxes), default=0)
        low = [b.text.replace(" ", "").upper() for b in boxes if b.y > h * 0.55]
        letters = sum(1 for t in low if len(t) == 1 and t.isalpha())
        rows = sum(1 for t in low if len(t) >= 4 and (t in "QWERTYUIOP" or t in "ASDFGHJKL" or t in "ZXCVBNM"))
        return letters >= 8 or rows >= 2

    async def _wait_spotlight_results(self, query: str, timeout_s: float = 2.0) -> bool:
        """Until a Spotlight result below the search field mentions the query (or timeout_s)."""
        words = ocr._norm(query).split()
        key = words[0] if words else ""
        t0 = time.monotonic()
        while True:
            boxes = await self.read_text(accurate=False)
            if any(b.y > 160 and key and key in ocr._norm(b.text) for b in boxes if b.y < 740):
                return True
            if time.monotonic() - t0 > timeout_s:
                return False
            await asyncio.sleep(0.15)
            await self.screenshot()

    async def _spotlight_visible(self, accurate: bool) -> bool:
        labels = " ".join(ocr._norm(b.text) for b in await self.read_text(accurate=accurate))
        return any(k in labels for k in self.SPOTLIGHT_LABELS)

    async def _open_spotlight(self) -> bool:
        """Open Spotlight and confirm it. cmd+space toggles Spotlight and does nothing in some apps (then typed
        text would go to the app), so: unless we left Spotlight open ourselves, go Home first (no text field
        has focus there), press cmd+space, and confirm by a large screen change (overlay + keyboard: measured
        187-579 cells) or Spotlight's own labels."""
        if self.spotlight_left_open:
            if self.last_jpeg is None:
                await self.screenshot()
            if await self._spotlight_visible(accurate=False):
                return True
        await self.dismiss_result_card()  # a leftover phone_info card blocks cmd+space
        if self.last_action != "go_home":
            await self.go_home()
        before = self.last_thumb
        snap, self.snap = self.snap, True
        try:
            await self._exec(["key cmd+space"], settle_ms=250, no_change_ms=500)
        finally:
            self.snap = snap
        # Spotlight fades in (cross-fade transitions are on), and a short settle can catch it half drawn:
        # keep looking for up to ~1.5 s rather than judging one frame.
        t0 = time.monotonic()
        while True:
            if before is not None and self.last_thumb is not None and len(before) == len(self.last_thumb):
                moved = sum(1 for x, y in zip(before, self.last_thumb, strict=True) if abs(x - y) > CELL_DELTA)
                if moved >= 120:
                    return True
            if await self._spotlight_visible(accurate=time.monotonic() - t0 > 0.6):
                return True
            if time.monotonic() - t0 > 1.5:
                break
            await asyncio.sleep(0.2)
            await self.screenshot()
        log.info("spotlight check: no Spotlight after cmd+space on the Home Screen")
        return False

    async def nudge(self) -> None:
        """Move the pointer a hair and back: user activity for iOS's idle timer, nothing tapped."""
        m = await self._mapper()
        ax, ay = m.to_abs(*m.cursor)
        await self.stick.cmd(f"abs {min(ax + 400, 32767)} {ay}")
        await asyncio.sleep(0.05)
        await self.stick.cmd(f"abs {ax} {ay}")

    async def reset(self) -> None:
        try:
            await self.stick.cmd("reset")
        except (StickError, httpx.HTTPError):
            pass

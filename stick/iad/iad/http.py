"""Tiny HTTP API: POST /cmd (one command line), GET /status, GET /snap (newest mirrored frame as JPEG).

When IAD_TOKEN is set, every request must carry `Authorization: Bearer <token>`: the API moves a real phone's
pointer, so anyone on the LAN must not be able to use it.
"""

import asyncio
import hmac
import io
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

log = logging.getLogger("iad.http")

FRAMES = Path(os.environ.get("IAD_FRAMES", "/run/ia"))


def latest_frame() -> tuple[bytes, float] | None:
    """Newest complete JPEG that uxplay's multifilesink wrote, and its age in seconds."""
    stamped = []
    for f in FRAMES.glob("frame-*.jpg"):
        try:  # UxPlay deletes old frames all the time: one vanishing must not hide the others
            stamped.append((f.stat().st_mtime, f))
        except OSError:
            continue
    files = [f for _, f in sorted(stamped, key=lambda p: p[0], reverse=True)]
    for f in files[:3]:
        try:
            data = f.read_bytes()
            age = time.time() - f.stat().st_mtime
        except OSError:
            continue
        if data.startswith(b"\xff\xd8") and data.rstrip(b"\x00").endswith(b"\xff\xd9"):
            return data, age
    return None


def newest_frame_time() -> float | None:  # kept for diagnostics
    """mtime of the newest frame file, or None: cheap enough to poll every 20 ms."""
    newest = None
    try:
        for f in FRAMES.glob("frame-*.jpg"):
            m = f.stat().st_mtime
            newest = m if newest is None or m > newest else newest
    except OSError:
        return None
    return newest


CELL_DELTA = 12  # a thumbnail cell must change by more than this (0-255) to count
MIN_CELLS = 2
MIN_WAIT_S = 0.25
FLICKER_CELLS = 10  # after a visible change, frame-to-frame flicker below this many cells (sharpening) is "still"  # after the last command, before "still" may end the wait: apps can take a moment to react
_thumb_cache: dict[bytes, bytes] = {}


def _thumb(data: bytes) -> bytes:
    """24x52 grayscale thumbnail, decoded at 1/8 scale (about 8 ms on the stick). Mirroring sends a rough frame
    and then sharper ones for a second or two, so the bytes keep changing while the picture doesn't: compare
    what frames look like, not their bytes."""
    import hashlib

    key = hashlib.blake2b(data, digest_size=16).digest()
    if key not in _thumb_cache:
        try:
            from PIL import Image

            im = Image.open(io.BytesIO(data))
            im.draft("L", (74, 160))
            _thumb_cache.clear() if len(_thumb_cache) > 64 else None
            _thumb_cache[key] = im.convert("L").resize((24, 52), Image.Resampling.BOX).tobytes()
        except Exception:  # noqa: BLE001 - no Pillow or a bad frame: fall back to exact content
            _thumb_cache[key] = key
    return _thumb_cache[key]


def newest_digest() -> bytes | None:
    frame = latest_frame()
    return _thumb(frame[0]) if frame else None


def _cells(a: bytes, b: bytes) -> int:
    return sum(1 for x, y in zip(a, b, strict=True) if abs(x - y) > CELL_DELTA)


def looks_different(a: bytes | None, b: bytes | None) -> bool:
    if a is None or b is None or len(a) != len(b):
        return a != b
    return sum(1 for x, y in zip(a, b, strict=True) if abs(x - y) > CELL_DELTA) >= MIN_CELLS


async def settle(base: bytes | None, settle_s: float, no_change_s: float, max_s: float,
                 poll_s: float = 0.03) -> bool:
    """After an action, wait until the picture looks different from `base` and then stays the same for
    settle_s, or no_change_s passes with no visible change. Returns whether it changed."""
    t0 = time.monotonic()
    changed, last, last_change = False, base, t0
    while True:
        now = time.monotonic()
        d = newest_digest()
        if d is not None and looks_different(d, last):
            moved = _cells(d, last) if (changed and d is not None and last is not None and len(d) == len(last)) else 99
            changed = changed or looks_different(d, base)
            last = d
            if moved >= FLICKER_CELLS:
                last_change = now
        if changed and now - last_change >= settle_s and now - t0 >= MIN_WAIT_S:
            return True
        if not changed and now - t0 >= no_change_s:
            return False
        if now - t0 >= max_s:
            return changed
        await asyncio.sleep(poll_s)


def _socket_inodes(comm: str, proc: Path) -> set[str]:
    """Inodes of the sockets held by processes named `comm`."""
    inodes: set[str] = set()
    for pid in proc.iterdir():
        if not pid.name.isdigit():
            continue
        try:
            if (pid / "comm").read_text().strip() != comm:
                continue
            for fd in (pid / "fd").iterdir():
                target = os.readlink(fd)
                if target.startswith("socket:["):
                    inodes.add(target[8:-1])
        except OSError:
            continue
    return inodes


def mirror_clients(comm: str = "uxplay", proc: Path = Path("/proc")) -> int:
    """Established TCP connections held by UxPlay: 0 means no phone is mirroring (or pairing).
    UxPlay picks its ports at random, so match its sockets by inode rather than by port."""
    inodes = _socket_inodes(comm, proc)
    if not inodes:
        return 0
    n = 0
    for table in ("net/tcp", "net/tcp6"):
        try:
            rows = (proc / table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) > 9 and f[3] == "01" and f[9] in inodes:
                n += 1
    return n


def _query(path: str) -> dict[str, str]:
    from urllib.parse import parse_qsl

    return dict(parse_qsl(path.partition("?")[2]))


class Api:
    def __init__(self, run: Callable[[str], Awaitable[str]], status: Callable[[], Awaitable[dict]],
                 token: str | None = None):
        self.run = run
        self.status = status
        self.token = token or None
        self.inbox_token: str | None = None  # the phone's shortcuts post with this token; it can't control anything
        self.inbox: list[dict] = []

    def authorized(self, headers: dict[str, str], path: str = "") -> bool:
        given = headers.get("authorization", "").removeprefix("Bearer ").strip()
        if path == "/inbox" and self.inbox_token and hmac.compare_digest(given.encode(), self.inbox_token.encode()):
            return True
        if self.token is None:
            return True
        return hmac.compare_digest(given.encode(), self.token.encode())

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            lines = head.decode("latin-1").split("\r\n")
            verb, path, _ = lines[0].split(" ", 2)
            headers = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in lines[1:] if h)}
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            if self.authorized(headers, path.split("?")[0]):
                code, ctype, out, extra = await self.route(verb, path.split("?")[0], body, _query(path))
            else:
                code, ctype, out, extra = 401, "text/plain", b"unauthorized\n", {}
        except (TimeoutError, asyncio.IncompleteReadError, ValueError, asyncio.LimitOverrunError):
            code, ctype, out, extra = 400, "text/plain", b"bad request\n", {}
        hdrs = {"Content-Type": ctype, "Content-Length": str(len(out)), "Connection": "close", **extra}
        writer.write(f"HTTP/1.1 {code} {'OK' if code == 200 else 'ERR'}\r\n".encode()
                     + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()).encode() + b"\r\n" + out)
        try:
            await writer.drain()
        finally:
            writer.close()

    async def route(self, verb: str, path: str, body: bytes, query: dict | None = None) -> tuple[int, str, bytes, dict]:
        query = query or {}
        if verb == "POST" and path == "/cmd":
            line = body.decode("utf-8", "replace").rstrip("\r\n")
            t0 = time.monotonic()
            reply = await self.run(line)
            log.info("%s -> %s (%.0f ms)", line[:60], reply, (time.monotonic() - t0) * 1000)
            return 200, "text/plain", (reply + "\n").encode(), {}
        if verb == "GET" and path == "/status":
            return 200, "application/json", json.dumps(await self.status()).encode(), {}
        if verb == "POST" and path == "/act":
            # Several command lines ("sleep S" pauses), then wait on the stick for the screen to settle and reply
            # with the newest frame: one round trip per action instead of one per command and status poll.
            t0 = time.monotonic()
            base = newest_digest()
            for line in body.decode("utf-8", "replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                if line.startswith("sleep "):
                    await asyncio.sleep(min(float(line.split()[1]), 30.0))
                    continue
                reply = await self.run(line)
                if reply.startswith("err"):
                    return 400, "text/plain", (f"{line.split(' ')[0]}: {reply[4:]}\n").encode(), {}
            q = query
            changed = await settle(base, float(q.get("settle_ms", 300)) / 1000,
                                   float(q.get("no_change_ms", 700)) / 1000, float(q.get("max_ms", 4000)) / 1000)
            act_ms = int((time.monotonic() - t0) * 1000)
            status = json.dumps(await self.status())
            newest = latest_frame()
            frame = newest if q.get("snap", "1") == "1" else None
            import base64

            thumb = base64.b64encode(_thumb(newest[0])).decode() if newest else ""
            extra = {"X-Act-Ms": str(act_ms), "X-New-Frame": "1" if changed else "0", "X-Status": status,
                     "X-Thumb": thumb, "X-Frame-Age-Ms": str(int(newest[1] * 1000)) if newest else ""}
            if frame is None:
                return 200, "application/json", status.encode(), extra
            data, age = frame
            return 200, "image/jpeg", data, {**extra, "X-Frame-Age-Ms": str(int(age * 1000))}
        if verb == "POST" and path == "/inbox":
            # From an iPhone shortcut: {"kind": ..., ...}. Kept in memory, newest last, for the Mac to collect.
            try:
                item = json.loads(body.decode("utf-8", "replace") or "{}")
            except ValueError:
                return 400, "text/plain", b"bad json\n", {}
            item = item if isinstance(item, dict) else {"value": item}
            item["_t"] = time.time()
            self.inbox.append(item)
            del self.inbox[:-20]
            return 200, "application/json", b'{"ok": true}', {}
        if verb == "GET" and path == "/inbox":
            since = float(query.get("since", 0))
            return 200, "application/json", json.dumps([i for i in self.inbox if i["_t"] > since]).encode(), {}
        if verb == "GET" and path == "/snap":
            frame = latest_frame()
            if frame is None:
                return 503, "text/plain", b"no frame: start Screen Mirroring\n", {}
            data, age = frame
            return 200, "image/jpeg", data, {"X-Frame-Age-Ms": str(int(age * 1000))}
        return 404, "text/plain", b"not found\n", {}

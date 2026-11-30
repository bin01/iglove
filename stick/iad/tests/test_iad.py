import asyncio
import time

import pytest

from iad import reports as r
from iad.commands import Runner, pace


class FakeSink:
    def __init__(self, transport: str = "ble", ready: bool = True):
        self.transport = transport
        self.ready = ready
        self.sent: list[tuple[float, int, bytes]] = []

    def not_ready(self):
        return None if self.ready else "Bluetooth HID not paired"

    async def send(self, report_id: int, data: bytes) -> None:
        assert len(data) == r.INPUT_SIZES[report_id]
        self.sent.append((time.monotonic(), report_id, data))

    def of(self, rid: int) -> list[bytes]:
        return [d for _, i, d in self.sent if i == rid]


def test_report_map_matches_firmware_sizes():
    m = r.report_map()
    assert m.count(bytes([0x85, r.MOUSE_ID])) == 1
    assert bytes([0x85, r.ABS_MOUSE_ID]) in m
    assert m.startswith(bytes([0x05, 0x01, 0x09, 0x02, 0xA1, 0x01]))
    # abs_mouse.h's body, 3 buttons (8 made iOS ignore the pointer)
    assert r.ABS_MOUSE[8:] == bytes([0x09, 0x01, 0xA1, 0x00, 0x05, 0x09, 0x19, 0x01, 0x29, 0x03]) + r.ABS_MOUSE[18:]
    assert r.INPUT_SIZES[r.ABS_MOUSE_ID] == 6
    assert m.count(0xC0) >= 6


def test_encoders():
    assert r.abs_mouse(1, 32767, 0) == bytes([1, 0xFF, 0x7F, 0, 0, 0])
    assert r.abs_mouse(0, 99999, -5) == bytes([0, 0xFF, 0x7F, 0, 0, 0])
    assert r.mouse(0, -127, 127, -1) == bytes([0, 0x81, 0x7F, 0xFF, 0])
    assert r.mouse(0, -500, 500) == bytes([0, 0x81, 0x7F, 0, 0])
    assert r.keyboard(r.MOD_GUI, (0x2C,)) == bytes([8, 0, 0x2C, 0, 0, 0, 0, 0])
    assert r.consumer(r.AC_HOME) == bytes([0x23, 0x02])


@pytest.mark.parametrize("c", [chr(i) for i in range(32, 127)])
def test_every_printable_ascii_has_a_key(c):
    assert r.char_key(c) is not None


def test_char_keys():
    assert r.char_key("a") == (0, 0x04)
    assert r.char_key("A") == (r.MOD_SHIFT, 0x04)
    assert r.char_key("0") == (0, 0x27)
    assert r.char_key("!") == (r.MOD_SHIFT, 0x1E)
    assert r.char_key("é") is None


def test_pace_sums_exactly_with_equal_steps():
    steps = pace(103, -47, 10)
    assert sum(s[0] for s in steps) == 103 and sum(s[1] for s in steps) == -47
    assert len(steps) == 12
    assert pace(0, 0, 10) == []


async def test_not_paired_is_an_error():
    runner = Runner(FakeSink(ready=False))
    assert await runner.run("click") == "err Bluetooth HID not paired"
    assert await runner.run("ping") == "ok"


async def test_abs_tap_moves_then_waits_then_presses():
    sink = FakeSink()
    runner = Runner(sink)
    assert await runner.run("abs 16383 32767") == "ok"
    assert await runner.run("click") == "ok"
    reps = sink.sent
    assert reps[0][2] == r.abs_mouse(0, 16383, 32767)
    assert reps[1][2] == r.abs_mouse(1, 16383, 32767)
    assert reps[2][2] == r.abs_mouse(0, 16383, 32767)
    assert reps[1][0] - reps[0][0] >= 0.055  # ABS_SETTLE
    assert reps[2][0] - reps[1][0] >= 0.055  # CLICK_HOLD


async def test_abs_drag_glides_with_button_held():
    sink = FakeSink()
    runner = Runner(sink)
    await runner.run("abs 1000 30000")
    await runner.run("press")
    await runner.run("abs 1000 10000 2000")
    await runner.run("release")
    held = [d for d in sink.of(r.ABS_MOUSE_ID) if d[0] == 1]
    assert len(held) == 1 + 20000 // 2000 + 1
    assert held[-1] == r.abs_mouse(1, 1000, 10000)
    assert sink.of(r.ABS_MOUSE_ID)[-1] == r.abs_mouse(0, 1000, 10000)


async def test_rel_home_and_move():
    sink = FakeSink()
    runner = Runner(sink, pointer="rel")
    assert await runner.run("abs 1 1") == "err unknown command"
    await runner.run("home")
    assert len(sink.of(r.MOUSE_ID)) == 25 + 10
    sink.sent.clear()
    await runner.run("move 30 0")
    assert sink.of(r.MOUSE_ID) == [r.mouse(0, 10, 0)] * 3


async def test_press_for_releases_by_itself():
    sink = FakeSink()
    runner = Runner(sink)
    assert await runner.run("press_for 50") == "ok"
    assert runner.buttons == 1
    await asyncio.sleep(0.1)
    assert runner.buttons == 0
    assert await runner.run("press_for 0") == "err usage: press_for MS (1-60000)"


async def test_type_and_keys():
    sink = FakeSink()
    runner = Runner(sink)
    assert await runner.run("type Hi!") == "ok"
    assert sink.of(r.KEYBOARD_ID) == [
        r.keyboard(r.MOD_SHIFT, (0x0B,)), r.keyboard(), r.keyboard(0, (0x0C,)), r.keyboard(),
        r.keyboard(r.MOD_SHIFT, (0x1E,)), r.keyboard()]
    sink.sent.clear()
    assert await runner.run("key cmd+space") == "ok"
    assert sink.of(r.KEYBOARD_ID)[0] == r.keyboard(r.MOD_GUI, (0x2C,))
    assert await runner.run("key hyper") == "err unknown key"
    assert await runner.run("key eject") == "ok"
    assert sink.of(r.CONSUMER_ID) == [r.consumer(r.EJECT), r.consumer(0)]


async def test_homescreen_over_ble_points_to_swipe():
    assert (await Runner(FakeSink("ble")).run("homescreen")).startswith("err no Home key")
    sink = FakeSink("usb")
    assert await Runner(sink).run("homescreen") == "ok"
    assert sink.of(r.CONSUMER_ID)[0] == r.consumer(r.AC_HOME)


async def test_bad_numbers_are_usage_errors():
    assert await Runner(FakeSink()).run("abs x y") == "err usage"
    assert await Runner(FakeSink()).run("frobnicate") == "err unknown command"


def test_latest_frame_skips_partial(tmp_path, monkeypatch):
    import os

    from iad import http

    monkeypatch.setattr(http, "FRAMES", tmp_path)
    assert http.latest_frame() is None
    good = tmp_path / "frame-00001.jpg"
    good.write_bytes(b"\xff\xd8 jpeg \xff\xd9")
    partial = tmp_path / "frame-00002.jpg"
    partial.write_bytes(b"\xff\xd8 half")
    os.utime(good, (1, time.time() - 5))
    frame = http.latest_frame()
    assert frame and frame[0].endswith(b"\xff\xd9") and frame[1] >= 4


async def _request(api, raw: bytes) -> bytes:
    import asyncio

    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    out = bytearray()

    class W:
        def write(self, b):
            out.extend(b)

        async def drain(self):
            pass

        def close(self):
            pass

    await api.handle(reader, W())
    return bytes(out)


async def test_api_token_required():
    from iad.http import Api

    async def run(line):
        return "ok"

    async def status():
        return {"ready": "ok"}

    api = Api(run, status, token="s3cret")
    denied = await _request(api, b"GET /status HTTP/1.1\r\nHost: x\r\n\r\n")
    assert denied.startswith(b"HTTP/1.1 401")
    wrong = await _request(api, b"GET /status HTTP/1.1\r\nAuthorization: Bearer nope\r\n\r\n")
    assert wrong.startswith(b"HTTP/1.1 401")
    ok = await _request(api, b"GET /status HTTP/1.1\r\nAuthorization: Bearer s3cret\r\n\r\n")
    assert ok.startswith(b"HTTP/1.1 200") and b'"ready": "ok"' in ok


async def test_api_open_without_token():
    from iad.http import Api

    async def run(line):
        return "ok"

    async def status():
        return {}

    api = Api(run, status)
    assert (await _request(api, b"POST /cmd HTTP/1.1\r\nContent-Length: 5\r\n\r\nclick")).startswith(b"HTTP/1.1 200")


def test_mirror_clients_counts_uxplay_established_sockets(tmp_path):
    import os

    from iad.http import mirror_clients

    proc = tmp_path
    (proc / "net").mkdir()
    (proc / "net" / "tcp").write_text("hdr\n")
    (proc / "net" / "tcp6").write_text(
        "hdr\n"
        "0: A:B6AD C:C5FC 01 0 0 0 1000 0 111 1\n"  # uxplay, established
        "1: A:1B58 0:0 0A 0 0 0 1000 0 222 1\n"  # uxplay, listening
        "2: A:0016 C:C5FD 01 0 0 0 0 0 333 1\n"  # sshd, established
    )
    for pid, comm, inodes in (("666", "uxplay", ["111", "222"]), ("700", "sshd", ["333"])):
        d = proc / pid / "fd"
        d.mkdir(parents=True)
        (proc / pid / "comm").write_text(comm + "\n")
        for i, ino in enumerate(inodes):
            os.symlink(f"socket:[{ino}]", d / str(i))
    assert mirror_clients("uxplay", proc) == 1
    assert mirror_clients("nothing", proc) == 0


async def test_act_runs_lines_waits_for_settle_and_returns_frame(tmp_path, monkeypatch):
    import asyncio
    import time

    import iad.http as h

    monkeypatch.setattr(h, "FRAMES", tmp_path)
    jpeg = b"\xff\xd8" + b"x" * 10 + b"\xff\xd9"
    jpeg2 = b"\xff\xd8" + b"y" * 10 + b"\xff\xd9"
    ran = []

    async def run(line):
        ran.append(line)
        if line == "click":  # the phone redraws 100 ms later, with different content
            async def later():
                await asyncio.sleep(0.1)
                (tmp_path / "frame-00002.jpg").write_bytes(jpeg2)
            asyncio.get_running_loop().create_task(later())
        return "ok"

    async def status():
        return {"ready": "ok"}

    (tmp_path / "frame-00001.jpg").write_bytes(jpeg)
    old = time.time() - 5
    import os

    os.utime(tmp_path / "frame-00001.jpg", (old, old))
    api = h.Api(run, status)
    body = b"abs 1 2\nsleep 0.01\nclick\n"
    t0 = time.monotonic()
    out = await _request(api, b"POST /act?settle_ms=150&no_change_ms=500 HTTP/1.1\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n" + body)
    took = time.monotonic() - t0
    assert out.startswith(b"HTTP/1.1 200") and b"X-New-Frame: 1" in out and out.endswith(jpeg2)
    assert ran == ["abs 1 2", "click"] and 0.24 <= took < 1.0



async def test_settle_ignores_rewrites_of_an_unchanged_screen(tmp_path, monkeypatch):
    import asyncio
    import time

    import iad.http as h

    monkeypatch.setattr(h, "FRAMES", tmp_path)
    same = b"\xff\xd8same\xff\xd9"  # not decodable: falls back to exact content
    (tmp_path / "frame-00001.jpg").write_bytes(same)
    base = h.newest_digest()

    async def rewrite():  # UxPlay writing the same picture again every 50 ms
        for i in range(2, 30):
            await asyncio.sleep(0.05)
            (tmp_path / f"frame-{i:05d}.jpg").write_bytes(same)

    task = asyncio.get_running_loop().create_task(rewrite())
    t0 = time.monotonic()
    changed = await h.settle(base, 0.2, 0.4, 3.0)
    task.cancel()
    assert not changed and 0.35 <= time.monotonic() - t0 < 0.8



def test_thumbnails_ignore_mirroring_sharpening_but_see_real_changes():
    import io

    from PIL import Image, ImageDraw

    import iad.http as h

    def jpeg(img, q):
        out = io.BytesIO()
        img.save(out, "JPEG", quality=q)
        return out.getvalue()

    screen = Image.new("RGB", (589, 1280), (240, 240, 245))
    ImageDraw.Draw(screen).rectangle((40, 300, 550, 360), fill=(255, 255, 255))
    rough, sharp = jpeg(screen, 30), jpeg(screen, 90)
    assert rough != sharp and not h.looks_different(h._thumb(rough), h._thumb(sharp))
    toggled = screen.copy()
    ImageDraw.Draw(toggled).ellipse((470, 310, 540, 350), fill=(52, 199, 89))  # a switch turning green
    assert h.looks_different(h._thumb(sharp), h._thumb(jpeg(toggled, 90)))



async def test_inbox_takes_posts_with_its_own_token_and_nothing_else():
    import json

    from iad.http import Api

    async def run(line):
        return "ok"

    async def status():
        return {}

    api = Api(run, status, token="main")
    api.inbox_token = "inbox"
    api.inbox = []
    body = b'{"kind": "info", "battery": 44}'
    ok = await _request(api, b"POST /inbox HTTP/1.1\r\nAuthorization: Bearer inbox\r\nContent-Length: "
                        + str(len(body)).encode() + b"\r\n\r\n" + body)
    assert ok.startswith(b"HTTP/1.1 200")
    denied = await _request(api, b"POST /cmd HTTP/1.1\r\nAuthorization: Bearer inbox\r\nContent-Length: 5\r\n\r\nclick")
    assert denied.startswith(b"HTTP/1.1 401")  # the inbox token can't drive the phone
    got = await _request(api, b"GET /inbox?since=0 HTTP/1.1\r\nAuthorization: Bearer main\r\n\r\n")
    items = json.loads(got.split(b"\r\n\r\n", 1)[1])
    assert items[0]["battery"] == 44 and items[0]["kind"] == "info"



async def test_button_command_clicks_an_extra_mouse_button():
    sink = FakeSink()
    runner = Runner(sink)
    assert await runner.run("abs 100 200") == "ok"
    assert await runner.run("button 3") == "ok"
    reps = sink.of(r.ABS_MOUSE_ID)
    assert reps[-2] == r.abs_mouse(0x04, 100, 200) and reps[-1] == r.abs_mouse(0, 100, 200)
    assert (await runner.run("button 4")).startswith("err usage")

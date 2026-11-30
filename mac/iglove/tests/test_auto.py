"""AutoStick: prefer the stick, fall back to iPhone Mirroring, never replay commands that may have run."""

import httpx
import pytest

from iglove import auto
from iglove.auto import AutoStick
from iglove.stick import StickError

READY = {"udc": "configured", "ready": "ok", "mirror_clients": 1, "frame_age_ms": 40}
NO_SCREEN = {"udc": "configured", "ready": "ok", "mirror_clients": 0, "frame_age_ms": None}


class FakeStick:
    url = "http://stick"

    def __init__(self, status=READY, fail=None):
        self.st, self.fail, self.ran = status, fail, []

    async def status(self):
        if self.fail:
            raise self.fail
        return self.st

    async def act(self, lines, *a, **k):
        if self.fail:
            raise self.fail
        self.ran.append(list(lines))
        return b"stick", self.st, 40, None

    async def aclose(self):
        pass


class FakeMirror:
    url = "mirror"

    def __init__(self, open_=True):
        self.open, self.ran = open_, []
        self.pid = self.wid = None

    async def _window(self):
        if not self.open:
            raise StickError("no window")
        return 1, 2

    async def status(self):
        if not self.open:
            return {"backend": "mirror", "ready": "no window", "mirror_clients": 0, "frame_age_ms": None}
        return {"backend": "mirror", "ready": "ok", "mirror_clients": 1, "frame_age_ms": 0}

    async def act(self, lines, *a, **k):
        self.ran.append(list(lines))
        return b"mirror", await self.status(), 0, None


@pytest.mark.asyncio
async def test_prefers_stick_when_ready():
    s, m = FakeStick(), FakeMirror()
    a = AutoStick(s, m)  # type: ignore[arg-type]
    jpeg, *_ = await a.act(["click"], 0, 0, 0)
    assert jpeg == b"stick" and s.ran == [["click"]] and m.ran == []


@pytest.mark.asyncio
async def test_unreachable_stick_runs_whole_action_on_mirror():
    s, m = FakeStick(fail=httpx.ConnectError("down")), FakeMirror()
    a = AutoStick(s, m)  # type: ignore[arg-type]
    jpeg, *_ = await a.act(["click"], 0, 0, 0)
    assert jpeg == b"mirror" and m.ran == [["click"]]
    assert a.current is m


@pytest.mark.asyncio
async def test_stick_without_screen_only_looks_through_mirror():
    s, m = FakeStick(status=NO_SCREEN), FakeMirror()
    a = AutoStick(s, m)  # type: ignore[arg-type]
    jpeg, *_ = await a.act(["click"], 0, 0, 0)
    assert jpeg == b"mirror" and s.ran == [["click"]] and m.ran == [[]]  # the click is not repeated


@pytest.mark.asyncio
async def test_no_mirror_window_keeps_stick_errors():
    s, m = FakeStick(fail=httpx.ConnectError("down")), FakeMirror(open_=False)
    a = AutoStick(s, m)  # type: ignore[arg-type]
    with pytest.raises(httpx.ConnectError):
        await a.act([], 0, 0, 0)


@pytest.mark.asyncio
async def test_moves_back_to_stick_once_ready(monkeypatch):
    s, m = FakeStick(fail=httpx.ConnectError("down")), FakeMirror()
    a = AutoStick(s, m)  # type: ignore[arg-type]
    await a.act([], 0, 0, 0)
    assert a.current is m
    s.fail = None
    monkeypatch.setattr(auto, "RECHECK_S", 0.0)
    jpeg, *_ = await a.act([], 0, 0, 0)
    assert jpeg == b"stick" and a.current is s


class UnsetStick(FakeStick):
    configured = False


@pytest.mark.asyncio
async def test_no_stick_set_up_goes_straight_to_mirror():
    s, m = UnsetStick(), FakeMirror()
    a = AutoStick(s, m)  # type: ignore[arg-type]
    assert a.current is m
    jpeg, *_ = await a.act(["click"], 0, 0, 0)
    assert jpeg == b"mirror" and m.ran == [["click"]] and s.ran == []


@pytest.mark.asyncio
async def test_no_stick_and_no_window_reports_mirroring(monkeypatch):
    s, m = UnsetStick(), FakeMirror(open_=False)
    monkeypatch.setattr(auto, "RECHECK_S", 0.0)
    a = AutoStick(s, m)  # type: ignore[arg-type]
    st = await a.status()
    assert st["backend"] == "mirror"


@pytest.mark.asyncio
async def test_rejected_token_falls_back_to_mirror():
    s, m = FakeStick(fail=StickError("the stick rejected the API token")), FakeMirror()
    a = AutoStick(s, m)  # type: ignore[arg-type]
    st = await a.status()
    assert st["backend"] == "mirror" and a.current is m

"""The daemon, tools and task runner against a fake stick and a fake `claude`: no phone needed."""

import asyncio
import io
import json
import os
import stat
import time

import httpx
import pytest
from PIL import Image

from iglove import config
from iglove.backend import IPhoneError, LocalBackend
from iglove.core import Busy, Core
from iglove.device import Device, NotReady, readiness
from iglove.store import Store
from iglove.tools import build_server


def jpeg(w=718, h=1560, shade=90) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), (shade % 256,) * 3).save(out, "JPEG")
    return out.getvalue()


class FakeStick:
    """Frames: a new frame `react_ms` after any command (the phone redraws), otherwise the screen is still."""

    url = "http://fake-stick"

    def __init__(self, react_ms=100, live=True, static=False, **status):
        self.cmds: list[str] = []
        self.static = static  # True: commands never change what the screen shows
        self.react_ms, self.live = react_ms, live
        self.last_frame = time.monotonic() - 10
        self.status_extra = {"backend": "usb", "ready": "ok", "udc": "configured", "mirror_clients": 1, **status}

    def _tick(self):
        if self.live and self.cmds and self.pending is not None and time.monotonic() >= self.pending:
            self.last_frame, self.pending = self.pending, None

    pending: float | None = None

    async def cmd(self, line):
        self.cmds.append(line)
        if line.split()[0] not in ("reset",):
            self.pending = time.monotonic() + self.react_ms / 1000
        return "ok"

    async def status(self):
        self._tick()
        return {**self.status_extra, "frame_age_ms": int((time.monotonic() - self.last_frame) * 1000)}

    async def snap(self):
        self._tick()
        changes = 0 if self.static else sum(1 for c in self.cmds if c.split()[0] not in ("abs", "reset"))
        return jpeg(shade=90 + 40 * changes), int((time.monotonic() - self.last_frame) * 1000)


class FastStick(FakeStick):
    """Also speaks the one-request /act: lines run in order, then the frame comes back with the status."""

    async def act(self, lines, settle_ms, no_change_ms, max_ms, snap=True):
        for line in lines:
            if line.startswith("sleep "):
                await asyncio.sleep(float(line.split()[1]))
            else:
                await self.cmd(line)
        if lines:
            await asyncio.sleep(self.react_ms / 1000)
        st = await self.status()
        jpeg_, age = await self.snap()
        return (jpeg_ if snap else None), st, age, None


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(config, "DB", tmp_path / "runs.db")
    return tmp_path


def make_core(home, stick=None) -> tuple[Core, FakeStick]:
    stick = stick or FakeStick()
    core = Core(Device(stick), Store(home / "runs.db", home / "runs"))  # type: ignore[arg-type]
    return core, stick


def test_readiness_messages():
    assert readiness({"udc": "configured", "ready": "ok", "mirror_clients": 1, "frame_age_ms": 5}) is None
    assert readiness({"udc": "powered", "ready": "ok"})[0] == "not_plugged"  # type: ignore[index]
    assert readiness({"udc": "suspended", "ready": "phone usb asleep"})[0] == "asleep"  # type: ignore[index]
    assert readiness({"udc": "configured", "ready": "ok", "mirror_clients": 0, "frame_age_ms": 5})[0] == "no_mirror"  # type: ignore[index]
    assert readiness({"udc": "configured", "ready": "ok", "frame_age_ms": None})[0] == "no_mirror"  # type: ignore[index]


async def test_screenshot_resizes_and_logs_session(home):
    core, _ = make_core(home)
    shot = await core.screenshot("tester")
    assert (shot.width, shot.height) == (589, 1280)
    runs = core.runs()
    assert runs[0]["kind"] == "session" and runs[0]["caller"] == "tester"
    steps = core.store.steps(runs[0]["id"])
    assert steps[0]["action"] == "screenshot" and steps[0]["shot"] == "shot-001.jpg"
    assert (home / "runs" / runs[0]["id"] / "shot-001.jpg").exists()


async def test_stale_screen_that_wakes_is_fine_and_one_that_doesnt_is_asleep(home):
    core, stick = make_core(home)
    await core.screenshot("t")  # live: the pointer wiggle produces a frame
    assert any(c.startswith("abs") for c in stick.cmds)
    dead, _ = make_core(home, FakeStick(live=False))
    with pytest.raises(NotReady) as e:
        await dead.screenshot("t")
    assert e.value.code == "asleep" and "Auto-Lock" in str(e.value)


async def test_act_waits_for_the_screen_to_settle(home):
    core, stick = make_core(home, FakeStick(react_ms=150))
    await core.screenshot("t")
    t0 = time.monotonic()
    result, changed, shot = await core.act("t", "tap", {"x": 294, "y": 640})
    took = time.monotonic() - t0
    assert result == "ok" and changed and shot is not None
    assert 0.45 <= took < 2.5  # 150 ms to react + 350 ms still
    assert stick.cmds[-2:] == ["abs 16384 16396", "click"]  # (294,640) of 589x1280


async def test_act_without_visible_change_returns_after_no_change_window(home):
    core, stick = make_core(home, FakeStick(live=False, static=True))
    stick.last_frame = time.monotonic()  # fresh frame, so no wake check
    await core.screenshot("t")
    t0 = time.monotonic()
    result, changed, _ = await core.act("t", "press_key", {"combo": "Return"}, want_shot=False)
    assert not changed and result == "ok, but the screen did not change"
    assert 0.75 <= time.monotonic() - t0 < 2.5


async def test_type_text_rejects_non_ascii(home):
    core, _ = make_core(home)
    with pytest.raises(Exception, match="can't be typed"):
        await core.act("t", "type_text", {"text": "café"})
    steps = core.store.steps(core.runs()[0]["id"])
    assert steps[-1]["error"] and "can't be typed" in steps[-1]["error"]


async def test_busy_while_a_task_runs(home):
    core, _ = make_core(home)
    core.active_task = core.store.create_run("task", "voice-agent", "do a thing")
    from iglove.core import TaskState

    core.tasks[core.active_task] = TaskState(core.active_task, "do a thing")
    with pytest.raises(Busy, match="busy with task"):
        await core.act("other", "tap", {"x": 1, "y": 1})
    await core.screenshot("task", task_id=core.active_task)  # the task itself may act


async def test_approval_round_trip(home):
    core, _ = make_core(home)
    run_id = core.store.create_run("task", "voice-agent", "send a message")
    waiter = asyncio.create_task(core.request_approval(run_id, "Send 'hi' to Mom?"))
    await asyncio.sleep(0.05)
    pending = core.store.pending_approvals(run_id)
    assert pending and pending[0]["question"] == "Send 'hi' to Mom?"
    assert core.decide(pending[0]["id"], "approve", "voice-agent")["status"] == "approved"
    assert await asyncio.wait_for(waiter, 2) == "approved"
    acts = [st["action"] for st in core.store.steps(run_id)]
    assert acts == ["request_approval", "approval_answer"]
    assert core.decide(pending[0]["id"], "deny", "voice-agent")["note"] == "already decided"


async def test_approval_times_out_as_denied(home, monkeypatch):
    monkeypatch.setattr(config, "APPROVAL_TIMEOUT_S", 0.1)
    core, _ = make_core(home)
    run_id = core.store.create_run("task", "voice-agent", "x")
    assert await core.request_approval(run_id, "Delete it?") == "timed_out"


FAKE_CLAUDE = """#!/bin/sh
# Pretends to be `claude -p ... --output-format stream-json`.
echo '{"type":"assistant","message":{"content":[{"type":"text","text":"Opening Settings."}]}}'
sleep 0.2
echo '{"type":"result","subtype":"success","is_error":false,"result":"Opened Settings > Wi-Fi.","num_turns":3,"total_cost_usd":0.01}'
"""


async def test_task_runs_claude_and_records_the_result(home, monkeypatch, tmp_path):
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    core, stick = make_core(home)
    tid = await core.start_task("Open Settings and go to Wi-Fi", "voice-agent")
    view = await core.wait_task(tid, 5)
    assert view["status"] == "done" and view["result"] == "Opened Settings > Wi-Fi." and view["turns"] == 3
    assert core.active_task is None and stick.cmds[-1] == "reset"
    await core.act("next-agent", "press_key", {"combo": "Return"})  # the phone is free the moment it says done
    mcp = json.loads((home / "runs" / tid / "mcp.json").read_text())
    assert mcp["mcpServers"]["iglove"]["args"][-2:] == ["--task", tid]


async def test_tool_sets():
    core_tools = {t.name for t in (await build_server(LocalBackend(None)).list_tools())}  # type: ignore[arg-type]
    task_tools = {t.name for t in (await build_server(LocalBackend(None), task_mode=True).list_tools())}  # type: ignore[arg-type]
    assert {"screenshot", "tap", "open_app", "run_task", "approve", "deny", "list_runs"} <= core_tools
    assert "request_approval" in task_tools and not {"run_task", "approve", "deny"} & task_tools


async def test_rest_api_errors_are_json_with_codes(home):
    from iglove.daemon import create_app

    core, _ = make_core(home, FakeStick(udc="powered"))
    app = create_app(core)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        h = (await c.get("/v1/health")).json()
        assert h["ok"] is False and h["code"] == "not_plugged"
        r = await c.post("/v1/act", json={"action": "tap", "args": {"x": 1, "y": 1}})
        assert r.status_code == 503 and r.json()["code"] == "not_plugged"
        r = await c.get("/v1/tasks/task-nope")
        assert r.status_code == 404


async def test_local_backend_translates_errors(home):
    core, _ = make_core(home, FakeStick(mirror_clients=0))
    with pytest.raises(IPhoneError) as e:
        await LocalBackend(core, "t").screenshot()
    assert e.value.code == "no_mirror" and "Screen Mirroring" in str(e.value)


async def test_mcp_tools_return_an_image_and_text(home):
    core, _ = make_core(home)
    server = build_server(LocalBackend(core, "t"))
    shot = await server.call_tool("screenshot", {})
    assert not shot.is_error and [b.type for b in shot.content] == ["image", "text"]
    tapped = await server.call_tool("tap", {"x": 10, "y": 10})
    assert [b.type for b in tapped.content] == ["image", "text"] and "ok" in tapped.content[1].text



def test_screen_changed_ignores_the_pointer():
    from iglove.device import THUMB_H, THUMB_W, screen_changed

    base = bytes([100]) * (THUMB_W * THUMB_H)
    moved = bytearray(base)
    moved[23 * THUMB_W + 16] = 200  # pointer cell
    moved[23 * THUMB_W + 17] = 200
    assert not screen_changed(base, bytes(moved), [(16, 23)])
    assert screen_changed(base, bytes(moved), [(0, 0)])  # same cells, but no pointer there
    toggled = bytearray(base)
    toggled[10 * THUMB_W + 20] = toggled[10 * THUMB_W + 21] = 30  # a switch flipping elsewhere
    assert screen_changed(base, bytes(toggled), [(16, 23)])


async def test_go_home_swipes_up_from_the_bottom_edge(home):
    core, stick = make_core(home)
    await core.screenshot("t")
    result, changed, _ = await core.act("t", "go_home", {})
    assert changed and result == "ok"
    assert "homescreen" not in stick.cmds
    assert any(c.startswith("abs ") and c.split()[2] == "32767" for c in stick.cmds)  # starts on the bottom edge


async def test_open_app_uses_spotlight(home, monkeypatch):
    core, stick = make_core(home)

    async def spotlight_is_open():
        await stick.cmd("key cmd+space")
        return True

    monkeypatch.setattr(core.device, "_open_spotlight", spotlight_is_open)
    await core.screenshot("t")
    result, changed, _ = await core.act("t", "open_app", {"name": "Settings"})
    assert changed and "opened" in result
    i = stick.cmds.index("key cmd+space")
    assert stick.cmds[i + 1:i + 4] == ["key cmd+a", "type Settings", "key enter"]


async def test_spotlight_never_types_when_it_did_not_open(home, monkeypatch):
    core, stick = make_core(home)
    await core.screenshot("t")

    async def closed():
        return False

    monkeypatch.setattr(core.device, "_open_spotlight", closed)
    with pytest.raises(Exception, match="nothing was typed"):
        await core.act("t", "spotlight", {"query": "Settings"})
    assert not any(c.startswith("type") or c == "key enter" for c in stick.cmds)


async def test_go_back_retries_then_explains(home):
    core, stick = make_core(home, FakeStick(static=True))
    stick.last_frame = time.monotonic()
    await core.screenshot("t")
    result, changed, _ = await core.act("t", "go_back", {})
    assert not changed and "Back button" in result
    assert sum(1 for c in stick.cmds if c == "press") == 2


async def test_keep_awake_nudges_only_when_enabled_idle_and_ready(home, monkeypatch):
    monkeypatch.setattr(config, "SETTINGS", home / "settings.json")
    core, stick = make_core(home)
    await core.screenshot("t")
    core.last_activity -= 120
    assert not await core.keep_awake_once()  # off by default
    core.set_settings(keep_awake=True, keep_awake_idle_s=60)
    n = len(stick.cmds)
    assert await core.keep_awake_once()
    assert all(c.startswith("abs") for c in stick.cmds[n:]) and len(stick.cmds) - n == 2  # moves only, no taps
    assert not await core.keep_awake_once()  # just nudged: not idle any more
    asleep, _ = make_core(home, FakeStick(udc="suspended"))
    asleep.set_settings(keep_awake=True)
    asleep.last_activity -= 120
    assert not await asleep.keep_awake_once()  # never pokes a locked phone
    assert config.load_settings()["keep_awake"] is True


async def test_fast_path_one_request_per_action(home):
    stick = FastStick(react_ms=50)
    core, _ = make_core(home, stick)
    await core.screenshot("t")
    calls = []
    orig = stick.act

    async def counting(*a, **k):
        calls.append(a[0])
        return await orig(*a, **k)

    stick.act = counting  # type: ignore[method-assign]
    result, changed, shot = await core.act("t", "tap", {"x": 294, "y": 640})
    assert changed and result == "ok" and shot is not None
    assert len(calls) == 1 and calls[0][-1] == "click"  # move + click + settle + frame: one round trip


async def test_fast_path_reports_why_not_ready(home):
    core, _ = make_core(home, FastStick(udc="suspended"))
    with pytest.raises(NotReady) as e:
        await core.screenshot("t")
    assert e.value.code == "asleep"



async def test_do_steps_runs_in_order_and_stops_at_a_failure(home):
    core, _ = make_core(home)
    await core.screenshot("t")
    result, shot = await core.act_many("t", [{"action": "press_key", "combo": "Return"},
                                             {"action": "type_text", "text": "hi"}])
    assert "1. press_key" in result and "2. type_text" in result and shot is not None
    result, _ = await core.act_many("t", [{"action": "type_text", "text": "café"},
                                          {"action": "press_key", "combo": "Return"}])
    assert "FAILED" in result and "stopped at step 1" in result and "2. press_key" not in result
    with pytest.raises(Exception, match="unknown action"):
        await core.act_many("t", [{"action": "reboot"}])



async def test_actions_are_traced_by_phase(home, monkeypatch):
    from iglove import trace

    monkeypatch.setattr(trace, "TRACES", home / "traces")
    core, _ = make_core(home, FastStick(react_ms=30))
    await core.screenshot("t")
    await core.act("t", "tap", {"x": 10, "y": 10})
    run_id = core.runs()[0]["id"]
    spans = trace.load(run_id)
    cats = {s["cat"] for s in spans}
    assert {"tool", "frame"} <= cats
    assert any(s["name"] == "tool:tap" for s in spans)
    tap = next(s for s in spans if s["name"] == "tool:tap")
    assert any(s.get("parent") == tap["span"] for s in spans)  # frame processing nests under the tool call
    assert trace.breakdown(spans)["tool"] > 0

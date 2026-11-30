"""The iPhone MCP tools, written once against Backend and served over stdio (`iglove mcp`) or HTTP (daemon /mcp)."""

import json
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import TextContent, ToolAnnotations

from .backend import Backend, IPhoneError
from .device import Shot

INSTRUCTIONS = """Drives the user's real iPhone, through a USB stick (a mouse and keyboard through AssistiveTouch, \
the screen via Screen Mirroring) or through macOS iPhone Mirroring.
Two ways to use it:
1. Step by step: call screenshot, then tap / swipe / scroll / type_text / press_key / open_app / go_home / go_back.
   Coordinates are pixels of the most recent screenshot. Actions return a fresh screenshot once the screen settles.
2. Hand off a whole goal: run_task("Open Settings and turn on Dark Mode") and poll task_status. The task asks for
   approval before risky steps: relay the question to the user, then call approve or deny.
Rules: ask the user before paying, buying, sending messages, deleting, or changing settings or accounts. Never type
a passcode or password. If a tool says the phone is locked or mirroring is off, tell the user what to do."""

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
ACT = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)


def _caller(ctx: Context | None, default: str) -> str:
    """The MCP client's name (e.g. "claude-code"), for the run history; falls back to `default`."""
    try:
        params = ctx.session.client_params  # type: ignore[union-attr]
        info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)
        return str(info.name) if info and info.name else default
    except Exception:  # noqa: BLE001 - no request context (tests, internal calls) or an older client
        return default


def _shot_content(s: Shot, note: str = "") -> list[Any]:
    text = f"{s.width}x{s.height} px screenshot, frame age {s.frame_age_ms} ms" + (f". {note}" if note else "")
    if s.text:
        text += f"\nText on screen (label @(x,y)):\n{s.text}"
    return [Image(data=s.jpeg, format="jpeg"), TextContent(type="text", text=text)]


def build_server(backend: Backend, task_mode: bool = False, default_caller: str = "mcp") -> MCPServer:
    """task_mode: the tool set the built-in task runner's claude gets (no task or approval control, plus
    request_approval)."""
    server = MCPServer("iglove", instructions=INSTRUCTIONS)

    def be(ctx: Context | None) -> Backend:
        return backend.for_caller(_caller(ctx, default_caller))

    async def guard(fn: Callable[[], Awaitable[Any]]) -> Any:
        try:
            return await fn()
        except IPhoneError as e:
            raise ToolError(f"[{e.code}] {e}") from e

    async def do(ctx: Context | None, action: str, args: dict, screenshot: bool) -> list[Any]:
        async def go():
            result, shot = await be(ctx).act(action, args, screenshot)
            return _shot_content(shot, result) if shot else [TextContent(type="text", text=result)]
        return await guard(go)

    @server.tool(annotations=READ, structured_output=False)
    async def status(ctx: Context) -> str:
        """Is the iPhone ready to drive? Reports the stick, USB, mirroring, any running task and pending approvals,
        and what the user must do if something is off."""
        return json.dumps(await guard(lambda: be(ctx).health()))

    @server.tool(annotations=READ, structured_output=False)
    async def screenshot(ctx: Context) -> list[Any]:
        """The iPhone's current screen. All x/y in other tools are pixels of the latest screenshot."""
        return await guard(lambda: _shot(be(ctx)))

    async def _shot(b: Backend) -> list[Any]:
        return _shot_content(await b.screenshot())

    @server.tool(annotations=ACT, structured_output=False)
    async def tap(x: int, y: int, ctx: Context, screenshot: bool = True) -> list[Any]:
        """Tap at (x, y). Returns the screen after it settles (screenshot=False to skip)."""
        return await do(ctx, "tap", {"x": x, "y": y}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def tap_text(text: str, ctx: Context, nth: int = 0, screenshot: bool = True) -> list[Any]:
        """Tap the on-screen text (a button, row or link label), found by text recognition: faster and more
        reliable than guessing coordinates. nth picks among several matches (0 = topmost)."""
        return await do(ctx, "tap_text", {"text": text, "nth": nth}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def spotlight(query: str, ctx: Context, open: bool = True, screenshot: bool = True) -> list[Any]:
        """Spotlight search, from anywhere. With open=True it opens the top result: an app ("Calculator"), a
        Settings page ("Wi-Fi", "Battery Health", "About"), or a web address ("example.com"). open=False leaves
        the results on screen, e.g. to read a calculation ("1234*5678") or pick a result."""
        return await do(ctx, "spotlight", {"query": query, "open": open}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def do_steps(steps: list[dict], ctx: Context, screenshot: bool = True) -> list[Any]:
        """Several actions in one call, in order, e.g. [{"action": "spotlight", "query": "Settings"},
        {"action": "tap_text", "text": "General"}, {"action": "tap_text", "text": "About"}]. Actions and their
        fields are the same as the single tools (tap x/y, tap_text text, type_text text, press_key combo, scroll
        x/y/direction/amount, swipe x1/y1/x2/y2, go_home, go_back, open_app name, spotlight query/open, wait
        seconds). Stops at the first step that fails or whose tap changes nothing; returns the screen after."""
        async def go():
            result, shot = await be(ctx).act_many(steps, screenshot)
            return _shot_content(shot, result) if shot else [TextContent(type="text", text=result)]
        return await guard(go)

    @server.tool(annotations=ACT, structured_output=False)
    async def settings_page(page: str, ctx: Context, screenshot: bool = True) -> list[Any]:
        """Open a page of the Settings app by name ("Wi-Fi", "Battery Health", "About", "iPhone Storage"), however
        Settings was left: backs out to its main page and uses Settings' own search."""
        return await do(ctx, "settings_page", {"page": page}, screenshot)

    @server.tool(annotations=READ, structured_output=False)
    async def phone_info(ctx: Context) -> str:
        """Battery level (%), Wi-Fi network name, iOS version and model in about 1.5 s, from a shortcut on the
        phone: use this instead of navigating Settings for any of these."""
        async def go():
            result, _ = await be(ctx).act("phone_info", {}, False)
            return result
        return await guard(go)

    @server.tool(annotations=READ, structured_output=False)
    async def screen_text(ctx: Context) -> str:
        """The current screen as recognised text lines with their positions: cheaper than a screenshot when you
        only need to read something."""
        async def go():
            return await be(ctx).screen_text()
        return await guard(go)

    @server.tool(annotations=ACT, structured_output=False)
    async def double_tap(x: int, y: int, ctx: Context, screenshot: bool = True) -> list[Any]:
        """Double tap at (x, y)."""
        return await do(ctx, "double_tap", {"x": x, "y": y}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def long_press(x: int, y: int, ctx: Context, ms: int = 700, screenshot: bool = True) -> list[Any]:
        """Touch and hold at (x, y) for ms milliseconds: context menus, rearranging icons."""
        return await do(ctx, "long_press", {"x": x, "y": y, "ms": ms}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def swipe(x1: int, y1: int, x2: int, y2: int, ctx: Context, fast: bool = False,
                    screenshot: bool = True) -> list[Any]:
        """Drag a finger from (x1, y1) to (x2, y2). fast=True flicks (paging, dismissing); otherwise a controlled
        drag (sliders, moving things)."""
        return await do(ctx, "swipe", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "fast": fast}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def scroll(x: int, y: int, ctx: Context, direction: str = "down", amount: int = 3,
                     screenshot: bool = True) -> list[Any]:
        """Scroll the content under (x, y). direction: up, down, left, right. amount: 1-8 (about 8% of the screen
        each)."""
        return await do(ctx, "scroll", {"x": x, "y": y, "direction": direction, "amount": amount}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def type_text(text: str, ctx: Context, screenshot: bool = True) -> list[Any]:
        """Type into the focused text field (tap the field first). US-keyboard ASCII only; a newline presses
        Return."""
        return await do(ctx, "type_text", {"text": text}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def press_key(combo: str, ctx: Context, screenshot: bool = True) -> list[Any]:
        """Press a key or combination: Return, BackSpace, Escape, Tab, Up/Down/Left/Right, cmd+a, cmd+c, cmd+v."""
        return await do(ctx, "press_key", {"combo": combo}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def go_home(ctx: Context, screenshot: bool = True) -> list[Any]:
        """Go to the Home Screen."""
        return await do(ctx, "go_home", {}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def go_back(ctx: Context, screenshot: bool = True) -> list[Any]:
        """Go back one screen (the swipe-from-left-edge gesture). If an app has a Back button, tapping it also
        works."""
        return await do(ctx, "go_back", {}, screenshot)

    @server.tool(annotations=ACT, structured_output=False)
    async def open_app(name: str, ctx: Context, screenshot: bool = True) -> list[Any]:
        """Open an app by name (Home Screen, Spotlight search, top result). Check the screenshot: the top result
        may not be the app you meant."""
        return await do(ctx, "open_app", {"name": name}, screenshot)

    @server.tool(annotations=READ, structured_output=False)
    async def wait(ctx: Context, seconds: float = 1.0, screenshot: bool = True) -> list[Any]:
        """Wait for loading or animations (max 30 s), then return the screen."""
        return await do(ctx, "wait", {"seconds": seconds}, screenshot)

    if task_mode:
        @server.tool(annotations=READ, structured_output=False)
        async def request_approval(question: str, ctx: Context) -> str:
            """Ask the user to approve a risky step (pay, buy, send, delete, change a setting or account, share
            data). One short sentence they can answer by voice. Returns approved, denied, timed_out or expired;
            go ahead only on approved."""
            return await guard(lambda: be(ctx).request_approval(question))
        return server

    @server.tool(annotations=ACT, structured_output=False)
    async def run_task(goal: str, ctx: Context, wait_s: float = 60, reuse: bool = True) -> str:
        """Hand a whole goal to the built-in iPhone agent (Claude), e.g. "Open Settings and go to Wi-Fi". Returns
        the task's state after up to wait_s seconds: done (with result), running (poll task_status), or
        waiting_approval (relay approval.question to the user, then approve or deny with approval.approval_id).
        Poll with task_status(task_id). A goal that succeeded before is replayed from its recorded route in a
        second or two (reuse=False forces a fresh run)."""
        return json.dumps(await guard(lambda: be(ctx).start_task(goal, wait_s, reuse)))

    @server.tool(annotations=READ, structured_output=False)
    async def task_status(task_id: str, ctx: Context, wait_s: float = 30) -> str:
        """A task's state. Waits up to wait_s seconds for it to finish or need approval."""
        return json.dumps(await guard(lambda: be(ctx).task_status(task_id, wait_s)))

    @server.tool(annotations=ACT, structured_output=False)
    async def stop_task(task_id: str, ctx: Context) -> str:
        """Stop a running task."""
        return json.dumps(await guard(lambda: be(ctx).stop_task(task_id)))

    @server.tool(annotations=ACT, structured_output=False)
    async def approve(approval_id: str, ctx: Context) -> str:
        """Approve a task's pending risky step. Only call this after the user said yes to that exact question."""
        return json.dumps(await guard(lambda: be(ctx).decide(approval_id, "approve")))

    @server.tool(annotations=ACT, structured_output=False)
    async def deny(approval_id: str, ctx: Context) -> str:
        """Deny a task's pending risky step; the task stops that step."""
        return json.dumps(await guard(lambda: be(ctx).decide(approval_id, "deny")))

    @server.tool(annotations=READ, structured_output=False)
    async def list_runs(ctx: Context, limit: int = 10) -> str:
        """Recent tasks and direct-control sessions: goal, status, result, time."""
        return json.dumps(await guard(lambda: be(ctx).runs(limit)))

    return server

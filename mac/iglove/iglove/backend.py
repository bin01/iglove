"""One interface for the tools and the CLI, two implementations: in the daemon (Local) and over HTTP (Remote).

The MCP tools are written once against Backend. The daemon's HTTP MCP endpoint uses LocalBackend; `iglove mcp`
(stdio) and the CLI use RemoteBackend, which talks to the daemon and starts it if it isn't running.
"""

import asyncio
import base64
import subprocess
import sys
import time
from typing import Any, Protocol

import httpx

from . import config
from .actions import Unsupported
from .core import Busy, Core, NotFound
from .device import NotReady, Shot
from .stick import StickError


class IPhoneError(RuntimeError):
    """Any failure, with a message meant for the agent (and, through a voice agent, the user)."""

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


class Backend(Protocol):
    def for_caller(self, caller: str) -> "Backend": ...
    async def health(self) -> dict: ...
    async def screenshot(self) -> Shot: ...
    async def act(self, action: str, args: dict, want_shot: bool = True) -> tuple[str, Shot | None]: ...
    async def start_task(self, goal: str, wait_s: float, reuse: bool = True) -> dict: ...
    async def task_status(self, task_id: str, wait_s: float) -> dict: ...
    async def stop_task(self, task_id: str) -> dict: ...
    async def decide(self, approval_id: str, decision: str) -> dict: ...
    async def pending_approvals(self) -> list[dict]: ...
    async def runs(self, limit: int) -> list[dict]: ...
    async def run_detail(self, run_id: str) -> dict: ...
    async def request_approval(self, question: str) -> str: ...
    async def screen_text(self) -> str: ...
    async def act_many(self, steps: list[dict], want_shot: bool = True) -> tuple[str, Shot | None]: ...


def _translate(e: Exception) -> IPhoneError:
    if isinstance(e, IPhoneError):
        return e
    if isinstance(e, NotReady):
        return IPhoneError(str(e), e.code)
    if isinstance(e, Busy):
        return IPhoneError(str(e), "busy")
    if isinstance(e, NotFound):
        return IPhoneError(str(e.args[0]), "not_found")
    if isinstance(e, (Unsupported, ValueError, KeyError)):
        return IPhoneError(str(e), "bad_request")
    if isinstance(e, StickError):
        return IPhoneError(f"stick: {e}", "stick")
    if isinstance(e, httpx.HTTPError):
        return IPhoneError(f"stick connection failed: {e}", "stick_unreachable")
    return IPhoneError(f"{type(e).__name__}: {e}")


class LocalBackend:
    def __init__(self, core: Core, caller: str = "mcp", task_id: str | None = None):
        self.core, self.caller, self.task_id = core, caller, task_id

    def for_caller(self, caller: str) -> "LocalBackend":
        return LocalBackend(self.core, caller, self.task_id)

    async def _guard(self, coro):
        try:
            return await coro
        except Exception as e:  # every failure becomes a readable IPhoneError
            raise _translate(e) from e

    async def health(self) -> dict:
        return await self._guard(self.core.health())

    async def screenshot(self) -> Shot:
        return await self._guard(self.core.screenshot(self.caller, self.task_id))

    async def act(self, action: str, args: dict, want_shot: bool = True) -> tuple[str, Shot | None]:
        result, _, shot = await self._guard(self.core.act(self.caller, action, args, self.task_id, want_shot))
        return result, shot

    async def start_task(self, goal: str, wait_s: float, reuse: bool = True) -> dict:
        async def go():
            tid = await self.core.start_task(goal, self.caller, reuse)
            return await self.core.wait_task(tid, wait_s)
        return await self._guard(go())

    async def task_status(self, task_id: str, wait_s: float) -> dict:
        return await self._guard(self.core.wait_task(task_id, wait_s))

    async def stop_task(self, task_id: str) -> dict:
        return await self._guard(self.core.stop_task(task_id))

    async def decide(self, approval_id: str, decision: str) -> dict:
        async def go():
            return self.core.decide(approval_id, decision, self.caller)
        return await self._guard(go())

    async def pending_approvals(self) -> list[dict]:
        return self.core.store.pending_approvals()

    async def screen_text(self) -> str:
        return await self._guard(self.core.screen_text(self.caller, self.task_id))

    async def act_many(self, steps: list[dict], want_shot: bool = True) -> tuple[str, Shot | None]:
        return await self._guard(self.core.act_many(self.caller, steps, self.task_id, want_shot))

    async def runs(self, limit: int) -> list[dict]:
        return self.core.runs(limit)

    async def run_detail(self, run_id: str) -> dict:
        async def go():
            return self.core.run_detail(run_id)
        return await self._guard(go())

    async def request_approval(self, question: str) -> str:
        if not self.task_id:
            raise IPhoneError("request_approval is only for tasks", "bad_request")
        return await self._guard(self.core.request_approval(self.task_id, question))


def shot_to_json(s: Shot | None) -> dict | None:
    if s is None:
        return None
    return {"jpeg_b64": base64.b64encode(s.jpeg).decode(), "width": s.width, "height": s.height,
            "frame_age_ms": s.frame_age_ms, "text": s.text}


def shot_from_json(d: dict | None) -> Shot | None:
    if not d:
        return None
    return Shot(base64.b64decode(d["jpeg_b64"]), d["width"], d["height"], d["frame_age_ms"], d.get("text", ""))


def _spawn_daemon() -> None:
    config.ensure_home()
    with open(config.LOG, "ab") as logf:
        subprocess.Popen([sys.executable, "-m", "iglove.cli", "serve"], stdout=logf, stderr=logf,
                         stdin=subprocess.DEVNULL, start_new_session=True)


class RemoteBackend:
    def __init__(self, url: str = config.DAEMON_URL, caller: str = "cli", task_id: str | None = None,
                 autostart: bool = True):
        headers = {"X-Task-Id": task_id} if task_id else {}
        self.url, self.autostart, self.caller, self.task_id = url, autostart, caller, task_id
        self.http = httpx.AsyncClient(base_url=url, headers=headers, timeout=httpx.Timeout(None, connect=3))

    async def _ensure_daemon(self) -> None:
        try:
            await self.http.get("/v1/ping", timeout=2)
            return
        except httpx.HTTPError:
            await asyncio.sleep(0.3)  # a daemon that is shutting down may still hold the port briefly
            if not self.autostart:
                raise IPhoneError(f"the iglove daemon is not running at {self.url}: start it with `iglove serve`",
                                  "no_daemon") from None
        await asyncio.to_thread(_spawn_daemon)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            try:
                await self.http.get("/v1/ping", timeout=1)
                return
            except httpx.HTTPError:
                continue
        raise IPhoneError(f"started the iglove daemon but it did not answer; see {config.LOG}", "no_daemon")

    async def _call(self, method: str, path: str, **kw) -> Any:
        kw["headers"] = {"X-Caller": self.caller}
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.TransportError:  # not running, or restarting: start it if needed and try once more
            await self._ensure_daemon()
            try:
                r = await self.http.request(method, path, **kw)
            except httpx.HTTPError as e:
                raise IPhoneError(f"lost the connection to the iglove daemon: {e!r}", "no_daemon") from e
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"error": r.text}
        if r.status_code >= 400:
            raise IPhoneError(data.get("error", r.text), data.get("code", "error"))
        return data

    def for_caller(self, caller: str) -> "RemoteBackend":
        self.caller = caller
        return self

    async def health(self) -> dict:
        return await self._call("GET", "/v1/health")

    async def screenshot(self) -> Shot:
        s = shot_from_json(await self._call("POST", "/v1/screenshot"))
        assert s
        return s

    async def act(self, action: str, args: dict, want_shot: bool = True) -> tuple[str, Shot | None]:
        d = await self._call("POST", "/v1/act", json={"action": action, "args": args, "screenshot": want_shot})
        return d["result"], shot_from_json(d.get("shot"))

    async def start_task(self, goal: str, wait_s: float, reuse: bool = True) -> dict:
        return await self._call("POST", "/v1/tasks", json={"goal": goal, "wait_s": wait_s, "reuse": reuse})

    async def task_status(self, task_id: str, wait_s: float) -> dict:
        return await self._call("GET", f"/v1/tasks/{task_id}", params={"wait_s": wait_s})

    async def stop_task(self, task_id: str) -> dict:
        return await self._call("POST", f"/v1/tasks/{task_id}/stop")

    async def decide(self, approval_id: str, decision: str) -> dict:
        return await self._call("POST", f"/v1/approvals/{approval_id}", json={"decision": decision})

    async def pending_approvals(self) -> list[dict]:
        return (await self._call("GET", "/v1/approvals"))["approvals"]

    async def runs(self, limit: int) -> list[dict]:
        return (await self._call("GET", "/v1/runs", params={"limit": limit}))["runs"]

    async def run_detail(self, run_id: str) -> dict:
        return await self._call("GET", f"/v1/runs/{run_id}")

    async def request_approval(self, question: str) -> str:
        return (await self._call("POST", "/v1/approvals/request", json={"question": question}))["status"]

    async def screen_text(self) -> str:
        return (await self._call("POST", "/v1/screen_text"))["text"]

    async def act_many(self, steps: list[dict], want_shot: bool = True) -> tuple[str, Shot | None]:
        d = await self._call("POST", "/v1/act_many", json={"steps": steps, "screenshot": want_shot})
        return d["result"], shot_from_json(d.get("shot"))

    async def settings(self, **changes) -> dict:
        if changes:
            return await self._call("POST", "/v1/settings", json=changes)
        return await self._call("GET", "/v1/settings")

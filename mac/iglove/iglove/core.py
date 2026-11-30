"""The daemon's state: one device, one controller at a time, tasks run by claude -p, approvals, history."""

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field

from . import config, planner, routes, trace
from .actions import Unsupported
from .device import Device, NotReady, Shot
from .stick import StickError
from .store import Store

log = logging.getLogger("iglove")

TASK_PROMPT = """You are operating a real iPhone (portrait) through the iglove tools: a mouse and keyboard plugged \
into the phone with AssistiveTouch, and screenshots from Screen Mirroring. Use only those tools. Be fast: every
tool call costs about a second, so take the shortest path and stop as soon as you have the answer.
- For battery level, Wi-Fi network name, iOS version or model, call phone_info first: about 1.5 s, no navigation.
- To open a page of the Settings app, call settings_page("Wi-Fi") (or "Battery Health", "About", "iPhone Storage",
  "Reduce Motion", ...): it handles Settings resuming on an old page and uses Settings' own search.
- Jump, don't navigate: spotlight("Wi-Fi") opens that Settings page directly; spotlight("Battery Health"),
  spotlight("About"), spotlight("Calculator"), spotlight("example.com") likewise. spotlight("1234*5678",
  open=False) shows a calculation's result without opening anything. If spotlight opens the Settings app on some
  other page (it resumes where it was), use the Settings search field instead: tap_text("Search"), type_text the
  page name, then tap_text the result.
- Prefer tap_text("Label") over tap(x, y). Every screenshot comes with the screen's text and positions.
- When you know the next few steps, send them together with do_steps (e.g. spotlight "Settings", tap_text
  "General", tap_text "About"): one call instead of three. It stops at the first step that fails.
- Actions return a fresh screenshot after the screen settles; don't call screenshot again after them.
- x/y are pixels of the latest screenshot. go_home, go_back, swipe, scroll, long_press, type_text (US ASCII,
  tap the field first) and press_key are there when needed.
- Before anything that pays or buys, sends a message, post or email, deletes data, changes a setting or account,
  or shares information, call request_approval with one short sentence the user can approve by voice, and only go
  ahead if it returns "approved". If it is denied or times out, stop and say so.
- Never type a passcode or password, and never try to unlock the phone. If the phone is locked, stop and say so.
- When done, reply with one or two plain sentences giving the answer (they may be read aloud)."""

BLOCKED = "Bash,Edit,Write,Read,Glob,Grep,NotebookEdit,WebFetch,WebSearch,Agent,Task,TodoWrite"


STEP_ACTIONS = frozenset({"tap", "tap_text", "double_tap", "long_press", "swipe", "scroll", "type_text",
                          "press_key", "go_home", "go_back", "open_app", "spotlight", "wait", "settings_page"})


class Busy(RuntimeError):
    pass


class NotFound(KeyError):
    pass


@dataclass
class TaskState:
    run_id: str
    goal: str
    proc: asyncio.subprocess.Process | None = None
    last_message: str = ""
    done: asyncio.Event = field(default_factory=asyncio.Event)
    reuse: bool = True
    attention: asyncio.Event = field(default_factory=asyncio.Event)  # set when an approval is waiting
    stopping: bool = False


class Core:
    def __init__(self, device: Device | None = None, store: Store | None = None):
        config.ensure_home()
        if device is None:
            which = config.load_settings().get("backend", "auto")
            if which == "mirror":
                from .mirror import MirrorStick

                device = Device(MirrorStick())  # type: ignore[arg-type]
            elif which == "auto":
                from .auto import AutoStick

                device = Device(AutoStick())  # type: ignore[arg-type]
        self.device = device or Device()
        self.store = store or Store()
        self.lock = asyncio.Lock()
        self.tasks: dict[str, TaskState] = {}
        self.active_task: str | None = None
        self.approval_events: dict[str, asyncio.Event] = {}
        self.last_activity = time.monotonic()
        self.settings = config.load_settings()
        self.last_nudge: float | None = None

    # access control: one controller at a time
    def check_access(self, task_id: str | None) -> None:
        if self.active_task and task_id != self.active_task:
            t = self.tasks[self.active_task]
            raise Busy(f"The iPhone is busy with task {t.run_id} ({t.goal!r}). Wait for it (task_status) or stop it "
                       "(stop_task).")

    # keep-awake: the phone's Auto-Lock may be capped (e.g. by a management profile), and once it locks the stick
    # can't wake it. When enabled, nudge the pointer after keep_awake_idle_s of no activity.
    def set_settings(self, **changes) -> dict:
        self.settings.update({k: v for k, v in changes.items() if k in config.DEFAULT_SETTINGS})
        config.save_settings(self.settings)
        return dict(self.settings)

    async def keep_awake_once(self) -> bool:
        if not self.settings.get("keep_awake") or self.lock.locked():
            return False
        if time.monotonic() - self.last_activity < float(self.settings.get("keep_awake_idle_s", 60)):
            return False
        try:
            st = await self.device.status()
        except NotReady:
            return False
        from .device import readiness

        if readiness(st) is not None:  # asleep, unplugged or not mirroring: nothing to keep awake
            return False
        async with self.lock:
            await self.device.nudge()
        self.last_activity = self.last_nudge = time.monotonic()
        return True

    async def keep_awake_loop(self) -> None:
        # Check often: with Low Power Mode, Auto-Lock is forced to 30 s, so a nudge must land well inside that.
        while True:
            await asyncio.sleep(min(5.0, float(self.settings.get("keep_awake_idle_s", 15)) / 3))
            try:
                await self.keep_awake_once()
            except Exception:
                log.debug("keep-awake nudge failed", exc_info=True)

    # direct control
    async def health(self) -> dict:
        h = await self.device.health()
        h["keep_awake"] = bool(self.settings.get("keep_awake"))
        h["active_task"] = self.active_task
        h["pending_approvals"] = len(self.store.pending_approvals())
        return h

    def _run_for(self, caller: str, task_id: str | None) -> str:
        return task_id if task_id else self.store.session_for(caller)

    async def screenshot(self, caller: str, task_id: str | None = None) -> Shot:
        self.check_access(task_id)
        run_id = self._run_for(caller, task_id)
        token = trace.set_trace(run_id)
        try:
            with trace.span("tool:screenshot", "tool", action="screenshot", caller=caller):
                async with self.lock:
                    t0 = time.monotonic()
                    shot = await self.device.screenshot()
                    self.last_activity = time.monotonic()
        finally:
            trace._trace.reset(token)
        self.store.add_step(run_id, "screenshot", {}, shot.jpeg, int((time.monotonic() - t0) * 1000))
        return shot

    async def screen_text(self, caller: str, task_id: str | None = None) -> str:
        from . import ocr

        self.check_access(task_id)
        async with self.lock:
            t0 = time.monotonic()
            shot = await self.device.screenshot()
            boxes = await self.device.read_text(accurate=True)
            self.last_activity = time.monotonic()
        self.store.add_step(self._run_for(caller, task_id), "screen_text", {}, shot.jpeg,
                            int((time.monotonic() - t0) * 1000))
        return f"screen {shot.width}x{shot.height}\n" + ocr.as_lines(boxes)

    async def act(self, caller: str, action: str, args: dict, task_id: str | None = None,
                  want_shot: bool = True) -> tuple[str, bool, Shot | None]:
        self.check_access(task_id)
        run_id = self._run_for(caller, task_id)
        t0 = time.monotonic()
        token = trace.set_trace(run_id)
        try:
            with trace.span(f"tool:{action}", "tool", action=action, caller=caller) as at:
                result, changed, full = await self._act_locked(run_id, action, args, want_shot, t0)
                at["changed"] = changed
        finally:
            trace._trace.reset(token)
        shot = full if want_shot else None
        self.store.add_step(run_id, action, args, full.jpeg if full else None, int((time.monotonic() - t0) * 1000),
                            None if changed else "screen did not change")
        return result, changed, shot

    async def _act_locked(self, run_id: str, action: str, args: dict, want_shot: bool,
                          t0: float) -> tuple[str, bool, Shot | None]:
        async with self.lock:
            try:
                result, changed, full = await self.device.act(action, args, snap=want_shot)
                self.last_activity = time.monotonic()
            except (NotReady, Unsupported, StickError) as e:
                self.store.add_step(run_id, action, args, None, int((time.monotonic() - t0) * 1000), str(e))
                raise
        return result, changed, full

    async def act_many(self, caller: str, steps: list[dict], task_id: str | None = None,
                       want_shot: bool = True) -> tuple[str, Shot | None]:
        """Several actions in one call, in order. Stops at the first that fails or (for a tap) changes nothing,
        and says which; the screen after the last step that ran is returned."""
        report, shot = [], None
        if not steps:
            raise Unsupported("do_steps needs at least one step")
        for i, st in enumerate(steps[:12], 1):
            st = dict(st)
            action = st.pop("action", "")
            if action not in STEP_ACTIONS:
                raise Unsupported(f"step {i}: unknown action {action!r}; use one of {sorted(STEP_ACTIONS)}")
            last = i == len(steps)
            try:
                # only the last step's screen is needed; tap/tap_text still report whether they changed it
                result, changed, got = await self.act(caller, action, st, task_id, want_shot=last and want_shot)
            except (NotReady, Unsupported, StickError) as e:
                report.append(f"{i}. {action} {st}: FAILED: {e}")
                if isinstance(e, NotReady):
                    raise
                shot = await self.screenshot(caller, task_id)
                return "\n".join(report + [f"stopped at step {i}; steps after it were not run"]), shot
            shot = got
            report.append(f"{i}. {action} {st}: {result}")
            if not changed and action in ("tap", "tap_text") and not last:
                return "\n".join(report + [f"stopped after step {i}: the screen did not change"]), shot
        return "\n".join(report), shot if want_shot else None

    # tasks
    async def start_task(self, goal: str, caller: str, reuse: bool = True) -> str:
        if self.active_task:
            self.check_access(None)
        claude = shutil.which("claude")
        if not claude:
            raise NotReady("no_claude", "The claude CLI is not on the daemon's PATH, so tasks can't run.")
        await self.device.require_ready()
        async with self.lock:
            await self.device.check_unlocked()
        run_id = self.store.create_run("task", caller, goal)
        state = TaskState(run_id, goal)
        self.tasks[run_id] = state
        self.active_task = run_id
        # Order: a plan that worked for this goal (validated, no model) > a recorded route > a fresh plan > the
        # full agent loop.
        route = routes.find(goal) if reuse and not planner.cached_plan(goal) else None
        state.reuse = reuse
        asyncio.create_task(self._replay(state, route, claude) if route else self._plan_or_drive(state, claude))
        return run_id

    async def _plan_or_drive(self, t: "TaskState", claude: str) -> None:
        """One planning call plus local execution; the full agent loop only if the plan hits a surprise."""
        if config.PLANNER:
            try:
                res = await planner.run_plan(self, t.run_id, t.goal, reuse=t.reuse)
            except (planner.PlanFailed, NotReady, Unsupported, StickError) as e:
                log.info("plan for %r handed back (%s)", t.goal, e)
                self.store.add_step(t.run_id, "plan_failed", {"reason": str(e)[:300]})
            else:
                await self._finish(t, "done", res.answer, turns=res.model_calls, cost_usd=None)
                return
        await self._drive(t, claude)

    async def _finish(self, t: "TaskState", status: str, result: str, **extra) -> None:
        run = self.store.get_run(t.run_id)
        if run:
            trace.record("task", "task", run["started"], time.time() - run["started"], trace_id=t.run_id,
                         status=status)
        await self.device.reset()
        self.active_task = None
        self.store.finish_run(t.run_id, status, result, **extra)
        t.done.set()
        t.attention.set()

    async def _replay(self, t: TaskState, route: "routes.Route", claude: str) -> None:
        """Repeat a route that worked before, without the model; on any mismatch run the task normally."""
        self.device.quick = True
        try:
            prev = None
            for step in route.steps:
                t.last_message = f"replaying {step['action']}"
                try:
                    _, changed, _ = await self.act("replay", step["action"], step["args"], t.run_id, want_shot=False)
                except Unsupported:
                    # Apps resume where they were: if we were backing out and the label isn't here yet, back out
                    # further (up to 3 more) before giving up.
                    if not (step["action"] == "tap_text" and prev == "go_back"):
                        raise
                    changed = False
                    for _ in range(3):
                        await self.act("replay", "go_back", {}, t.run_id, want_shot=False)
                        try:
                            _, changed, _ = await self.act("replay", "tap_text", step["args"], t.run_id,
                                                           want_shot=False)
                            break
                        except Unsupported:
                            continue
                    else:
                        raise
                prev = step["action"]
                # a jump, back or home that changes nothing means we're already there (later checks catch a wrong
                # screen); a tap that changes nothing is wrong
                if not changed and step["action"] in ("tap", "tap_text"):
                    raise routes.ReplayFailed(f"{step['action']} {step['args']} changed nothing")
            result, last_err = None, None
            for _ in range(6):  # a short settle may read too early: look again for up to ~1.5 s
                async with self.lock:
                    await self.device.screenshot()
                    boxes = await self.device.read_text(accurate=True)
                try:
                    if not routes.screen_matches(route, boxes):
                        raise routes.ReplayFailed("the final screen doesn't look like the recorded one")
                    result = routes.fill(route, boxes)
                    break
                except routes.ReplayFailed as e:
                    last_err = e
                    await asyncio.sleep(0.25)
            if result is None:
                raise last_err or routes.ReplayFailed("no answer on the final screen")
        except (routes.ReplayFailed, NotReady, Unsupported, StickError) as e:
            self.device.quick = False
            log.info("replay of %r failed (%s); running the task normally", t.goal, e)
            self.store.add_step(t.run_id, "replay_failed", {"reason": str(e)})
            await self._plan_or_drive(t, claude)
            return
        self.device.quick = False
        route.replays += 1
        routes.save(route)
        self.store.add_step(t.run_id, "replayed", {"route_from": route.source_run})
        run = self.store.get_run(t.run_id)
        if run:
            trace.record("task (replay)", "task", run["started"], time.time() - run["started"], trace_id=t.run_id)
        self.active_task = None
        self.store.finish_run(t.run_id, "done", result, turns=0, cost_usd=0.0)
        t.done.set()
        t.attention.set()

    async def _drive(self, t: TaskState, claude: str) -> None:
        run_dir = self.store.run_dir(t.run_id)
        mcp = {"mcpServers": {"iglove": {"command": sys.executable,
                                         "args": ["-m", "iglove.cli", "mcp", "--task", t.run_id],
                                         "env": {"IGLOVE_DAEMON_URL": config.DAEMON_URL,
                                                 "PYTHONPATH": os.pathsep.join(sys.path)}}}}
        (run_dir / "mcp.json").write_text(json.dumps(mcp, indent=2))
        cmd = [claude, "-p", t.goal, "--model", config.TASK_MODEL, "--effort", config.TASK_EFFORT,
               "--mcp-config", str(run_dir / "mcp.json"), "--strict-mcp-config", "--allowedTools", "mcp__iglove",
               "--disallowedTools", BLOCKED, "--append-system-prompt", TASK_PROMPT,
               "--output-format", "stream-json", "--verbose"]
        status, result, extra = "failed", None, {}
        try:
            t.proc = await asyncio.create_subprocess_exec(*cmd, cwd=run_dir, stdout=subprocess.PIPE,
                                                          stderr=subprocess.PIPE, limit=16 * 1024 * 1024)
            assert t.proc.stdout
            spawned = time.time()
            first_event: float | None = None
            waiting_since = spawned  # model time runs from the last tool result (or start) to its next message
            turn = 0
            with (run_dir / "transcript.jsonl").open("w") as raw:
                async for line in t.proc.stdout:
                    now = time.time()
                    raw.write(line.decode(errors="replace"))
                    raw.flush()
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if first_event is None:
                        first_event = now
                        trace.record("claude.start", "startup", spawned, now - spawned, trace_id=t.run_id)
                        waiting_since = now
                    if ev.get("type") == "assistant":
                        turn += 1
                        tools = [b.get("name", "").removeprefix("mcp__iglove__")
                                 for b in ev["message"].get("content", []) if b.get("type") == "tool_use"]
                        trace.record(f"model turn {turn}", "model", waiting_since, now - waiting_since,
                                     trace_id=t.run_id, turn=turn, tools=",".join(tools) or "answer")
                        waiting_since = now
                    elif ev.get("type") == "user":  # a tool result went back: the model starts thinking
                        waiting_since = now
                    if ev.get("type") == "assistant":
                        for b in ev["message"].get("content", []):
                            if b.get("type") == "text" and b["text"].strip():
                                t.last_message = b["text"].strip()
                    elif ev.get("type") == "result":
                        result = ev.get("result") or t.last_message
                        status = "done" if ev.get("subtype") == "success" and not ev.get("is_error") else "failed"
                        extra = {"turns": ev.get("num_turns"), "cost_usd": ev.get("total_cost_usd")}
            rc = await t.proc.wait()
            if result is None:
                err = (await t.proc.stderr.read()).decode(errors="replace").strip() if t.proc.stderr else ""
                result = err[-500:] or f"claude exited with code {rc}"
        except Exception as e:  # a task must always finish with a recorded status
            log.exception("task %s crashed", t.run_id)
            result = f"task runner error: {e}"
        if t.stopping:
            status, result = "stopped", (result or "stopped by request")
        for a in self.store.pending_approvals(t.run_id):
            self.store.decide_approval(a["id"], "expired", "task ended")
            if ev_ := self.approval_events.pop(a["id"], None):
                ev_.set()
        run = self.store.get_run(t.run_id)
        if run:
            trace.record("task", "task", run["started"], time.time() - run["started"], trace_id=t.run_id,
                         status=status)
        # Release the phone before reporting "done": a caller may act the moment it sees the result.
        await self.device.reset()
        self.active_task = None
        self.store.finish_run(t.run_id, status, result, **extra)
        t.done.set()
        t.attention.set()
        if status == "done" and result:
            asyncio.create_task(self._save_route(t.goal, t.run_id, result))

    async def _save_route(self, goal: str, run_id: str, result: str) -> None:
        """Compile the run into a route in the background (text recognition on its screenshots)."""
        try:
            route = await asyncio.to_thread(routes.compile_route, goal, run_id, self.store.steps(run_id),
                                            result, self.store.run_dir(run_id))
            if route and route.slots:
                routes.save(route)
                log.info("saved a route for %r: %d steps, %d values", goal, len(route.steps), len(route.slots))
        except Exception:
            log.warning("could not compile a route for %r", goal, exc_info=True)

    def task_view(self, run_id: str) -> dict:
        run = self.store.get_run(run_id)
        if not run or run["kind"] != "task":
            raise NotFound(f"no task {run_id}")
        t = self.tasks.get(run_id)
        pending = self.store.pending_approvals(run_id)
        view = {"task_id": run_id, "goal": run["goal"], "status": run["status"],
                "elapsed_s": round((run["ended"] or time.time()) - run["started"]),
                "steps": len(self.store.steps(run_id)), "result": run["result"],
                "last_message": t.last_message if t else None, "turns": run["turns"], "cost_usd": run["cost_usd"]}
        if pending:
            view["status"] = "waiting_approval"
            view["approval"] = {"approval_id": pending[0]["id"], "question": pending[0]["question"]}
        return view

    async def wait_task(self, run_id: str, wait_s: float) -> dict:
        """Wait up to wait_s for the task to finish or to need an approval; return its view."""
        t = self.tasks.get(run_id)
        if t:
            t.attention.clear()  # cleared before reading the state, so a change in between still wakes us
        view = self.task_view(run_id)
        if wait_s > 0 and t and view["status"] == "running":
            try:
                await asyncio.wait_for(t.attention.wait(), timeout=wait_s)
            except TimeoutError:
                pass
            view = self.task_view(run_id)
        return view

    async def stop_task(self, run_id: str) -> dict:
        t = self.tasks.get(run_id)
        if not t or t.done.is_set():
            return self.task_view(run_id)
        t.stopping = True
        if t.proc and t.proc.returncode is None:
            t.proc.terminate()
            try:
                await asyncio.wait_for(t.done.wait(), 10)
            except TimeoutError:
                t.proc.kill()
                await t.done.wait()
        return self.task_view(run_id)

    # approvals
    async def request_approval(self, run_id: str, question: str) -> str:
        aid = self.store.create_approval(run_id, question)
        self.store.add_step(run_id, "request_approval", {"approval_id": aid, "question": question})
        ev = asyncio.Event()
        self.approval_events[aid] = ev
        self.store.update_run(run_id, status="waiting_approval")
        if t := self.tasks.get(run_id):
            t.attention.set()
        notify("iPhone agent needs approval", f"{question} (iglove approve {aid})")
        try:
            await asyncio.wait_for(ev.wait(), timeout=config.APPROVAL_TIMEOUT_S)
        except TimeoutError:
            self.store.decide_approval(aid, "timed_out", "timeout")
        finally:
            self.approval_events.pop(aid, None)
        run = self.store.get_run(run_id)
        if run and run["status"] == "waiting_approval":
            self.store.update_run(run_id, status="running")
        decided = self.store.get_approval(aid)
        status = decided["status"] if decided else "expired"
        self.store.add_step(run_id, "approval_answer", {"approval_id": aid, "status": status,
                                                         "by": decided["decided_by"] if decided else None})
        return status

    def decide(self, aid: str, decision: str, by: str) -> dict:
        if decision not in ("approve", "deny"):
            raise ValueError("decision must be approve or deny")
        a = self.store.get_approval(aid)
        if not a:
            raise NotFound(f"no approval {aid}")
        if not self.store.decide_approval(aid, "approved" if decision == "approve" else "denied", by):
            return {"approval_id": aid, "status": a["status"], "note": "already decided"}
        if ev := self.approval_events.get(aid):
            ev.set()
        return {"approval_id": aid, "status": "approved" if decision == "approve" else "denied"}

    # history
    def runs(self, limit: int = 20) -> list[dict]:
        return [{k: r[k] for k in ("id", "kind", "goal", "caller", "status", "started", "ended", "result", "turns",
                                   "cost_usd")} for r in self.store.list_runs(limit)]

    def run_detail(self, run_id: str) -> dict:
        run = self.store.get_run(run_id)
        if not run:
            raise NotFound(f"no run {run_id}")
        return {**run, "dir": str(self.store.run_dir(run_id)), "steps": self.store.steps(run_id)}


def notify(title: str, text: str) -> None:
    """Best-effort macOS notification; never fails the caller."""
    if sys.platform != "darwin":
        return
    script = f"display notification {json.dumps(text)} with title {json.dumps(title)}"
    try:
        subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass

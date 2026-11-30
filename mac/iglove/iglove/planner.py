"""Plan once, execute locally, hand back on any surprise.

The agent loop spends one model turn (1.5-2.5 s) per step. Here the model is asked once for the whole plan; a
local decider (rules over the screen's text) carries it out, waiting only until each step's expected label shows,
and reads the answer itself (phone_info fields, or the value next to a label). Only if there is nothing to read
deterministically does a second short model call write the answer from the final screen's text. Any failed
expectation raises PlanFailed and the caller runs the normal agent loop instead.
"""

import asyncio
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field

from . import config, localmodel, ocr, trace

PLAN_PROMPT = """You plan actions on a real iPhone (iOS 27). Reply with ONLY a JSON object, no prose.
Goal: {goal}

Current screen text (label @(x,y)):
{screen}

Available steps (each a JSON object with "action" plus its fields; add "expect": "label" when you know a label
that must be on screen after the step):
- {{"action": "phone_info"}}: returns battery_level_percent, wifi_network, ios_version, model (fastest; no UI).
- {{"action": "settings_page", "page": "About"}}: opens a Settings page by name ("Wi-Fi", "Battery Health",
  "iPhone Storage", "About", "General"); handles Settings resuming elsewhere.
- {{"action": "spotlight", "query": "...", "open": true}}: Spotlight; open=true opens the top hit (an app or a web
  address); open=false leaves results on screen.
- {{"action": "open_app", "name": "Safari"}}
- {{"action": "tap_text", "text": "General"}}: tap the on-screen label (exact visible text).
- {{"action": "type_text", "text": "..."}}, {{"action": "press_key", "combo": "Return"}}
- {{"action": "scroll", "direction": "down", "amount": 3}}, {{"action": "go_back"}}, {{"action": "go_home"}},
  {{"action": "wait", "seconds": 1}}

Then say how to get the answer, one of:
- {{"from": "phone_info", "template": "This iPhone runs iOS {{ios_version}}."}}
- {{"from": "screen", "reads": [{{"name": "cap", "label": "Maximum Capacity"}}],
   "template": "Maximum Capacity is {{cap}}."}}: each read is the value shown on the same row as, or just below,
  the label on the final screen.
- {{"from": "describe"}}: the answer needs judgement; it will be written from the final screen.

Only add "expect" for a label you are certain will show (a Settings page title, a row you navigate to); never
guess page content. Rules: never plan anything that pays, buys, sends, deletes or changes a setting or account; if the goal needs that,
reply {{"refuse": "why"}}. Prefer phone_info and settings_page. Keep plans short. Follow the goal's method if it
names one (e.g. "by tapping the keys").
JSON shape: {{"steps": [...], "answer": {{...}}}}"""

ANSWER_PROMPT = """Goal: {goal}
The phone's final screen shows (label @(x,y)):
{screen}
Answer the goal in one or two plain sentences from this screen text only. If the screen doesn't show the answer,
reply exactly: UNKNOWN"""

ALLOWED = {"phone_info", "settings_page", "spotlight", "open_app", "tap_text", "type_text", "press_key", "scroll",
           "go_back", "go_home", "wait"}


class PlanFailed(RuntimeError):
    pass


@dataclass
class PlanResult:
    answer: str
    steps: list[dict] = field(default_factory=list)
    model_calls: int = 0


def _claude_json(prompt: str, run_id: str, name: str) -> str:
    claude = shutil.which("claude")
    if not claude:
        raise PlanFailed("claude CLI not found")
    t_wall, t0 = time.time(), time.perf_counter()
    r = subprocess.run([claude, "-p", prompt, "--model", config.TASK_MODEL, "--effort", "low",
                        "--output-format", "json", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                        "--disallowedTools", "Bash,Edit,Write,Read,Glob,Grep,WebFetch,WebSearch,Agent,Task"],
                       capture_output=True, text=True, timeout=120, check=False, cwd=config.HOME)
    trace.record(name, "model", t_wall, time.perf_counter() - t0, trace_id=run_id)
    if r.returncode != 0:
        raise PlanFailed(f"claude failed: {r.stderr.strip()[:200]}")
    try:
        return str(json.loads(r.stdout).get("result", "")).strip()
    except ValueError as e:
        raise PlanFailed(f"claude output was not JSON: {r.stdout[:200]}") from e


def parse_plan(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise PlanFailed(f"no JSON plan in: {text[:200]}")
    try:
        plan = json.loads(m.group(0))
    except ValueError as e:
        raise PlanFailed(f"bad JSON plan: {e}") from e
    if "refuse" in plan:
        raise PlanFailed(f"planner refused: {plan['refuse']}")
    steps = plan.get("steps") or []
    bad = [s.get("action") for s in steps if s.get("action") not in ALLOWED]
    if bad:
        raise PlanFailed(f"plan uses actions that aren't allowed: {bad}")
    if not isinstance(plan.get("answer"), dict):
        raise PlanFailed("plan has no answer spec")
    return plan


def read_value(boxes: list[ocr.TextBox], label: str) -> str | None:
    """The value on the same row right of `label`, or the line just below it."""
    anchors = [b for b in boxes if ocr._norm(b.text) == ocr._norm(label)] or \
        [b for b in boxes if ocr._norm(label) and ocr._norm(b.text).startswith(ocr._norm(label))]
    for a in anchors:
        row = sorted((b for b in boxes if b is not a and abs(b.center[1] - a.center[1]) <= 22 and b.x > a.x),
                     key=lambda b: b.x)
        if row:
            return row[-1].text.strip(" >›")
        rest = a.text[len(label):].strip(" :") if a.text.lower().startswith(label.lower()) else ""
        if rest:
            return rest
        below = sorted((b for b in boxes if 0 < b.center[1] - a.center[1] <= 70), key=lambda b: b.y)
        if below:
            return below[0].text.strip(" >›")
    return None


def fill(template: str, values: dict[str, str]) -> str:
    out = template
    for k, v in values.items():
        out = out.replace("{" + k + "}", str(v))
    if re.search(r"\{\w+\}", out):
        raise PlanFailed(f"answer template still has blanks: {out}")
    return out


def _cache_path():
    return config.HOME / "plans.json"


def cached_plan(goal: str) -> dict | None:
    from .routes import goal_key

    try:
        return json.loads(_cache_path().read_text()).get(goal_key(goal))
    except (OSError, ValueError):
        return None


def save_plan(goal: str, plan: dict) -> None:
    from .routes import goal_key

    try:
        plans = json.loads(_cache_path().read_text())
    except (OSError, ValueError):
        plans = {}
    plans[goal_key(goal)] = plan
    _cache_path().write_text(json.dumps(plans, indent=1))


async def run_plan(core, run_id: str, goal: str, reuse: bool = True) -> PlanResult:
    """Plan with one model call (or reuse a plan that worked for this goal), then execute and answer locally.
    Raises PlanFailed to hand back."""
    plan = cached_plan(goal) if reuse else None
    calls = 0
    if plan is None:
        async with core.lock:
            await core.device.screenshot()
            boxes = await core.device.read_text(accurate=False)
        screen = ocr.as_lines([b for b in boxes if b.y > 80][:60])
        plan_text = await asyncio.to_thread(_claude_json, PLAN_PROMPT.format(goal=goal, screen=screen), run_id,
                                            "model: plan")
        plan = parse_plan(plan_text)
        calls = 1
    core.store.add_step(run_id, "plan", {"plan": plan, "cached": calls == 0})
    result = await _execute(core, run_id, goal, plan)
    result.model_calls += calls
    if plan["answer"].get("from") in ("phone_info", "screen"):
        save_plan(goal, plan)  # deterministic answer: safe to repeat without the model
    return result


async def _execute(core, run_id: str, goal: str, plan: dict) -> PlanResult:
    info: dict[str, str] = {}
    confirmed = False  # did the last navigation step's expected label show? (gates the local model's answer)
    for st in plan["steps"]:
        st = dict(st)
        action, expect = st.pop("action"), st.pop("expect", None)
        if action == "phone_info":
            result, _, _ = await core.act("planner", "phone_info", {}, run_id, want_shot=False)
            info = json.loads(result)
            continue
        if action == "tap_text" and not await _wait_for(core, str(st.get("text", "")), 2.5):
            async with core.lock:
                visible = await core.device.read_text(accurate=True)
            label = await localmodel.pick_label(goal, str(st.get("text")),
                                                ocr.as_lines([b for b in visible if b.y > 80][:60]))
            core.store.add_step(run_id, "local_decision", {"wanted": st.get("text"), "picked": label})
            if not label or not ocr.find(visible, label):
                raise PlanFailed(f"{st.get('text')!r} isn't on screen and the local model was unsure")
            st["text"] = label
        _, changed, _ = await core.act("planner", action, st, run_id, want_shot=False)
        if action in ("tap_text",) and not changed:
            raise PlanFailed(f"{action} {st} changed nothing")
        if expect and not await _wait_for(core, expect):
            raise PlanFailed(f"expected {expect!r} after {action} {st}, not on screen")
        if action != "wait":
            confirmed = bool(expect)
    ans = plan["answer"]
    calls = 0
    if ans.get("from") == "phone_info":
        if not info:
            result, _, _ = await core.act("planner", "phone_info", {}, run_id, want_shot=False)
            info = json.loads(result)
        return PlanResult(fill(ans.get("template", ""), info), plan["steps"], calls)
    async with core.lock:
        await core.device.screenshot()
        final = await core.device.read_text(accurate=True)
    if ans.get("from") == "screen" and ans.get("reads"):
        values = {}
        for r in ans["reads"]:
            v = read_value(final, str(r.get("label", "")))
            if v is None:
                raise PlanFailed(f"no value next to {r.get('label')!r} on the final screen")
            values[str(r.get("name"))] = v
        return PlanResult(fill(ans.get("template", ""), values), plan["steps"], calls)
    screen = ocr.as_lines([b for b in final if b.y > 80][:80])
    # The local model (~0.3 s) answers only when the plan confirmed it reached the right screen, and only with
    # facts that are on it: measured, it once described the wrong screen when a page hadn't loaded.
    if confirmed:
        local = await localmodel.answer(goal, screen)
        if local and grounded(local, final):
            core.store.add_step(run_id, "local_answer", {"text": local})
            return PlanResult(local, plan["steps"], calls)
        core.store.add_step(run_id, "local_answer_rejected", {"text": local})
    text = await asyncio.to_thread(_claude_json, ANSWER_PROMPT.format(goal=goal, screen=screen), run_id,
                                   "model: answer")
    if not text or "UNKNOWN" in text or not grounded(text, final):
        raise PlanFailed("the final screen doesn't show the answer (or the answer isn't on it)")
    return PlanResult(text, plan["steps"], calls + 1)


def grounded(answer: str, boxes: list[ocr.TextBox]) -> bool:
    """Every number and quoted phrase in the answer appears in the screen's text."""
    screen = " ".join(b.text for b in boxes)
    flat = re.sub(r"\s+", " ", screen)
    for num in re.findall(r"\d+(?:[.,]\d+)*", answer):
        if num not in flat:
            return False
    for quoted in re.findall(r'["\u201c]([^"\u201d]{2,60})["\u201d]', answer):
        if ocr._norm(quoted) not in ocr._norm(flat):
            return False
    return True


async def _wait_for(core, label: str, timeout_s: float = 3.0) -> bool:
    """Early stop: done as soon as the expected label is visible (fast OCR first, accurate if needed)."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        async with core.lock:
            await core.device.screenshot()
            boxes = await core.device.read_text(accurate=time.monotonic() - t0 > 1.0)
        if ocr.find(boxes, label):
            return True
        await asyncio.sleep(0.15)
    return False

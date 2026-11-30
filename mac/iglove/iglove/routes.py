"""Route replay: repeat a goal that already succeeded without asking the model again.

After a task succeeds, its steps are compiled into a route:
- taps become tap_text on the label under the tap (text recognition on the screenshot just before it), so the
  route survives small layout shifts;
- no-op steps and detours (a tap undone by go_back) are dropped;
- the answer is turned into a template: each value from the model's answer that is visible on the final screen
  is recorded with the label next to it, and re-read from that spot on replay.
A route is not compiled when the task asked for approval (risky steps are never replayed silently).
On replay every tap_text checks its label is on screen, and every value must be found again; any miss raises
ReplayFailed, and the caller runs the task normally instead.
"""

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config, ocr

NAV = {"tap", "double_tap", "long_press", "tap_text"}
KEEP = {"tap", "double_tap", "long_press", "tap_text", "spotlight", "open_app", "type_text", "press_key", "scroll",
        "swipe", "go_home", "go_back", "wait", "settings_page"}
ROW_PX = 22  # boxes whose centres are this close vertically are on the same row


class ReplayFailed(RuntimeError):
    pass


@dataclass
class Slot:
    token: str  # the value as it appeared in the answer, e.g. "93%"
    anchor: str  # a label near it on the final screen ("" if none), e.g. "Maximum Capacity"
    relation: str  # where the value's box is from the anchor: "row" (right of it), "below", "self", or "pos"
    pattern: str  # regex for the whole text box holding the value, numbers as capture groups
    group: int = 0  # which capture group is the value (0: the whole box)
    x: int = 0  # the value box's centre on the screen it was recorded from
    y: int = 0


@dataclass
class Route:
    goal: str
    steps: list[dict]
    template: str
    slots: list[Slot] = field(default_factory=list)
    source_run: str = ""
    created: float = 0.0
    replays: int = 0
    checks: list[str] = field(default_factory=list)  # text the final screen showed (besides the values)


def goal_key(goal: str) -> str:
    return re.sub(r"\s+", " ", goal.strip().lower()).rstrip(".")


def _path() -> Path:
    return config.HOME / "routes.json"


def load_all() -> dict[str, Route]:
    try:
        raw = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    return {k: Route(**{**v, "slots": [Slot(**s) for s in v.get("slots", [])]}) for k, v in raw.items()}


def save(route: Route) -> None:
    routes = load_all()
    routes[goal_key(route.goal)] = route
    _path().write_text(json.dumps({k: asdict(v) for k, v in routes.items()}, indent=1))


def forget(goal: str) -> bool:
    routes = load_all()
    if routes.pop(goal_key(goal), None) is None:
        return False
    _path().write_text(json.dumps({k: asdict(v) for k, v in routes.items()}, indent=1))
    return True


def find(goal: str) -> Route | None:
    return load_all().get(goal_key(goal))


# compile

def _label_at(boxes: list[ocr.TextBox], x: int, y: int) -> tuple[str, int] | None:
    """The text box under (x, y), or the nearest one within reach on the same row; with its nth among matches."""
    inside = [b for b in boxes if b.x - 12 <= x <= b.x + b.w + 12 and b.y - 12 <= y <= b.y + b.h + 12]
    pick = min(inside, key=lambda b: abs(b.center[1] - y)) if inside else None
    if pick is None:
        row = [b for b in boxes if abs(b.center[1] - y) <= ROW_PX]  # tapping a row anywhere hits its label
        pick = min(row, key=lambda b: abs(b.center[0] - x)) if row else None
    if pick is None or not re.search(r"[A-Za-z]", pick.text):
        return None
    matches = ocr.find(boxes, pick.text)
    return pick.text, max(0, matches.index(pick)) if pick in matches else 0


STATUS_BAR_PX = 80


def _in_text(tok: str, text: str) -> bool:
    """tok occurs in text as a whole value: "51" is not in "512 GB", "93%" is in "is 93%,"."""
    return re.search(rf"(?<![\w.,]){re.escape(tok)}(?![\w]|[.,]\d)", text) is not None


def _wordy(text: str) -> bool:
    """Looks like a label: at least three letters ("Wi-Fi" counts)."""
    return len(re.findall(r"[A-Za-z]", text)) >= 3


NUM = r"\d+(?:[.,]\d+)*"


def _box_pattern(text: str, token: str) -> tuple[str, int] | None:
    """A regex for a text box like this one with every number as a group, and the group holding `token`."""
    nums = list(re.finditer(NUM, text))
    if not nums:
        return (re.escape(text), 0) if token == text else None
    pat, i, group = "", 0, 0
    for k, m in enumerate(nums, 1):
        pat += re.escape(text[i:m.start()]) + f"({NUM})"
        i = m.end()
        if group == 0 and m.start() <= text.find(token) < m.end() + 1 and token.strip().startswith(m.group(0)):
            group = k
    pat += re.escape(text[i:])
    if group == 0:
        return None
    return pat, group


def _value_pattern(token: str) -> str:
    out, i = "", 0
    for m in re.finditer(r"\d+(?:[.,]\d+)*", token):
        out += re.escape(token[i:m.start()]) + r"\d+(?:[.,]\d+)*"
        i = m.end()
    return out + re.escape(token[i:])


def _slots(result: str, boxes: list[ocr.TextBox]) -> list[Slot]:
    """Values the answer quotes from the final screen: each with the pattern of its text box, the label next to it
    (if any) and its position, so it can be read again from the same place."""
    slots: list[Slot] = []
    used: set[str] = set()
    for b in boxes:
        if b.y < STATUS_BAR_PX:  # clock, battery level: never part of an answer
            continue
        candidates = [b.text] + re.findall(NUM + r"(?:\s?(?:%|GB|MB|TB))?", b.text)
        for tok in candidates:
            tok = tok.strip()
            if len(tok) < 2 or tok in used or not _in_text(tok, result):
                continue
            numeric = bool(re.search(r"\d", tok))
            quoted = f'"{tok}"' in result or f"\u201c{tok}\u201d" in result
            if not (numeric or quoted):
                continue
            if numeric:
                bp = _box_pattern(b.text, tok)
                if bp is None:
                    continue
                pattern, group = bp
            else:
                pattern, group = r".+", 0
            row = [o for o in boxes if o is not b and abs(o.center[1] - b.center[1]) <= ROW_PX and o.x < b.x
                   and _wordy(o.text) and not re.search(r"\d", o.text)]
            above = [o for o in boxes if o is not b and 0 < b.center[1] - o.center[1] <= 140
                     and _wordy(o.text) and not re.search(r"\d", o.text)]
            if row:
                anchor, rel = max(row, key=lambda o: o.x).text, "row"
            elif above:
                anchor, rel = min(above, key=lambda o: b.center[1] - o.center[1]).text, "below"
            else:
                anchor, rel = "", "pos"
            used.add(tok)
            slots.append(Slot(tok, anchor, rel, pattern, group, *b.center))
    return slots


def compile_route(goal: str, run_id: str, steps: list[dict], result: str, run_dir: Path) -> Route | None:
    if any(s["action"] in ("request_approval", "approval_answer") for s in steps):
        return None
    out: list[dict] = []
    last_shot: Path | None = None
    for s in steps:
        action, args = s["action"], dict(s["args"])
        small = False
        if action in NAV and "x" in args and last_shot is not None:
            boxes = ocr.recognize(last_shot.read_bytes(), accurate=True)
            label = _label_at(boxes, int(args["x"]), int(args["y"]))
            if label and action == "tap":
                action, args = "tap_text", {"text": label[0], "nth": label[1]}
        if action in NAV:
            # batchable: the agent tapped without looking (no screenshot), or the screen barely changed
            small = (not s.get("shot") or last_shot is None
                     or _cells_changed(last_shot, run_dir / s["shot"]) < SMALL_CHANGE)
        if s.get("shot"):
            last_shot = run_dir / s["shot"]
        if action not in KEEP or (s.get("error") and action in NAV | {"go_back", "scroll", "swipe"}):
            continue
        if action == "wait":
            args = {"seconds": min(float(args.get("seconds", 1)), 2.0)}
        out.append({"action": action, "args": args, "small": small})
    # a jump (Spotlight, opening an app, Home) resets where we are: what came before it doesn't matter
    jumps = [i for i, st in enumerate(out) if st["action"] in ("spotlight", "open_app", "go_home", "settings_page")]
    if jumps:
        out = out[jumps[-1]:]
    # detours: a navigation immediately undone by go_back
    changed = True
    while changed:
        changed = False
        for i in range(1, len(out)):
            if out[i]["action"] == "go_back" and out[i - 1]["action"] in NAV:
                del out[i - 1:i + 1]
                changed = True
                break
    if not out or last_shot is None:
        return None
    final = ocr.recognize(last_shot.read_bytes(), accurate=True)
    slots = _slots(result, final)
    tokens = {sl.token for sl in slots}
    checks = [b.text for b in final if b.y > 80 and not any(t in b.text for t in tokens) and _wordy(b.text) or
              (b.y > 80 and re.search(r"[x×+\-÷]", b.text) and re.search(r"\d", b.text)
               and not any(t in b.text for t in tokens))]
    return Route(goal, _batch(out), result, slots, run_id, time.time(), checks=checks)


SMALL_CHANGE = 600  # thumbnail cells (of 1248): a keypad press (big display) changes up to ~400, a navigation 900+


def _cells_changed(a: Path, b: Path) -> int:
    from PIL import Image

    def th(p: Path) -> bytes:
        return Image.open(p).convert("L").resize((24, 52), Image.Resampling.BOX).tobytes()

    return sum(1 for x, y in zip(th(a), th(b), strict=True) if abs(x - y) > 20)


def _batch(steps: list[dict]) -> list[dict]:
    """Merge runs of 3+ taps that each changed only part of the screen (a keypad) into one tap_batch."""
    out: list[dict] = []
    run: list[dict] = []

    def flush():
        if len(run) >= 3:
            out.append({"action": "tap_batch", "args": {"taps": [r["args"] for r in run]}})
        else:
            out.extend(run)
        run.clear()

    for st in steps:
        if st["action"] in ("tap", "tap_text") and st.get("small"):
            run.append(st)
        else:
            flush()
            out.append(st)
    flush()
    for st in out:
        st.pop("small", None)
    return out


def screen_matches(route: Route, boxes: list[ocr.TextBox], need: float = 0.7) -> bool:
    """The replayed final screen shows most of the text the recorded one did (values aside)."""
    if not route.checks:
        return True
    seen = {ocr._norm(b.text) for b in boxes}
    hits = sum(1 for c in route.checks if ocr._norm(c) in seen)
    return hits / len(route.checks) >= need


# replay

POS_TOL = 120  # a re-read value must be about where it was recorded: same page, same layout


def _near(slot: Slot, b: ocr.TextBox) -> bool:
    return abs(b.center[0] - slot.x) <= POS_TOL * 2 and abs(b.center[1] - slot.y) <= POS_TOL


def _alike(slot: Slot, b: ocr.TextBox) -> bool:
    """A text value (a name) must look like the recorded one: similar length, not a sentence or the label."""
    if re.search(r"\d", slot.token):
        return True
    text = b.text.strip()
    return (len(text) <= 2 * len(slot.token) + 8 and len(text.split()) <= len(slot.token.split()) + 2
            and ocr._norm(slot.anchor) not in ocr._norm(text))


def read_slot(slot: Slot, boxes: list[ocr.TextBox]) -> str:
    """Re-read a value: boxes shaped like the recorded one, placed the same way relative to the label (or, with
    no label, nearest the recorded position); the value's group, with the recorded unit kept."""
    pat = re.compile(slot.pattern)
    shaped = [(b, m) for b in boxes if (m := pat.fullmatch(b.text.strip())) and _near(slot, b) and _alike(slot, b)]
    if slot.relation != "pos":
        anchors = [b for b in boxes if ocr._norm(b.text) == ocr._norm(slot.anchor)]
        picks = []
        for a in anchors:
            for b, m in shaped:
                dy = b.center[1] - a.center[1]
                if slot.relation == "row" and abs(dy) <= ROW_PX and b.x > a.x:
                    picks.append((abs(b.x - a.x), b, m))
                elif slot.relation == "below" and 0 < dy <= 160:
                    picks.append((dy, b, m))
        if not picks:
            raise ReplayFailed(f"could not re-read {slot.token!r} next to {slot.anchor!r}")
        _, b, m = min(picks, key=lambda p: p[0])
    else:
        near = [(abs(b.center[0] - slot.x) + abs(b.center[1] - slot.y), b, m) for b, m in shaped]
        near = [p for p in near if p[0] <= 200]
        if not near:
            raise ReplayFailed(f"could not re-read {slot.token!r} near {slot.x},{slot.y}")
        _, b, m = min(near, key=lambda p: p[0])
    if slot.group == 0:
        return b.text.strip()
    value = m.group(slot.group)
    num = re.match(NUM, slot.token)
    return value + (slot.token[len(num.group(0)):] if num else "")


def fill(route: Route, boxes: list[ocr.TextBox]) -> str:
    text = route.template
    for slot in route.slots:
        text = text.replace(slot.token, read_slot(slot, boxes))
    return text

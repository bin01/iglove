"""Tracing: where does the time go? Every phase of a run is a span written to TRACES/<trace>.jsonl.

A trace is a run (a task or a direct-control session). Spans nest (parent ids) and carry attributes. Categories
used by `iglove trace`:
  model     claude thinking between a tool result and its next tool call (from the stream's arrival times)
  startup   claude -p start until its first event
  tool      one tool call as the daemon handled it (contains the ones below)
  stick     the stick's own time for an action: commands plus waiting for the screen to settle (X-Act-Ms)
  network   the rest of that HTTP round trip: transfer of the frame and headers over Wi-Fi
  frame     decoding, resizing and thumbnailing a frame on the Mac
  ocr       text recognition
"""

import contextvars
import json
import time
import uuid
from contextlib import contextmanager

from . import config

TRACES = config.HOME / "traces"
_trace: contextvars.ContextVar[str | None] = contextvars.ContextVar("iglove_trace", default=None)
_parent: contextvars.ContextVar[str | None] = contextvars.ContextVar("iglove_span", default=None)


def set_trace(trace_id: str | None) -> contextvars.Token:
    return _trace.set(trace_id)


def current() -> str | None:
    return _trace.get()


def record(name: str, cat: str, start: float, dur_s: float, trace_id: str | None = None,
           parent: str | None = None, **attrs) -> str:
    """Write one finished span (start is time.time())."""
    span_id = uuid.uuid4().hex[:8]
    tid = trace_id or _trace.get()
    if not tid:
        return span_id
    TRACES.mkdir(parents=True, exist_ok=True)
    row = {"trace": tid, "span": span_id, "parent": parent or _parent.get(), "name": name, "cat": cat,
           "start": round(start, 4), "ms": round(dur_s * 1000, 1), **({"attrs": attrs} if attrs else {})}
    with (TRACES / f"{tid}.jsonl").open("a") as f:
        f.write(json.dumps(row, default=str) + "\n")
    return span_id


@contextmanager
def span(name: str, cat: str, **attrs):
    """Time a block; attributes can be added to the yielded dict while it runs."""
    span_id = uuid.uuid4().hex[:8]
    token = _parent.set(span_id)
    t_wall, t0 = time.time(), time.perf_counter()
    extra: dict = dict(attrs)
    try:
        yield extra
    except Exception as e:
        extra["error"] = f"{type(e).__name__}: {e}"[:200]
        raise
    finally:
        _parent.reset(token)
        tid = _trace.get()
        if tid:
            TRACES.mkdir(parents=True, exist_ok=True)
            row = {"trace": tid, "span": span_id, "parent": _parent.get(), "name": name, "cat": cat,
                   "start": round(t_wall, 4), "ms": round((time.perf_counter() - t0) * 1000, 1),
                   **({"attrs": extra} if extra else {})}
            with (TRACES / f"{tid}.jsonl").open("a") as f:
                f.write(json.dumps(row, default=str) + "\n")


def load(trace_id: str) -> list[dict]:
    p = TRACES / f"{trace_id}.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def breakdown(spans: list[dict]) -> dict[str, float]:
    """Milliseconds per category. Nested categories are reported on their own (tool contains stick, network,
    frame and ocr), so 'tool (other)' is what's left of tool time after those."""
    by: dict[str, float] = {}
    for s in spans:
        by[s["cat"]] = by.get(s["cat"], 0.0) + s["ms"]
    inner = sum(by.get(c, 0.0) for c in ("stick", "network", "frame", "ocr"))
    if "tool" in by:
        by["tool (other)"] = max(0.0, by["tool"] - inner)
    return by


def waterfall(spans: list[dict], width: int = 50) -> str:
    if not spans:
        return "(no spans)"
    t0 = min(s["start"] for s in spans)
    t1 = max(s["start"] + s["ms"] / 1000 for s in spans)
    total = max(t1 - t0, 1e-6)
    ids = {s["span"]: s for s in spans}

    def depth(s):
        d, p = 0, s.get("parent")
        while p in ids and d < 6:
            d, p = d + 1, ids[p].get("parent")
        return d

    lines = []
    for s in sorted(spans, key=lambda s: s["start"]):
        a = int((s["start"] - t0) / total * width)
        b = max(a + 1, int((s["start"] + s["ms"] / 1000 - t0) / total * width))
        bar = " " * a + "█" * (b - a)
        label = ("  " * depth(s) + s["name"])[:34]
        attrs = s.get("attrs", {})
        note = " ".join(f"{k}={v}" for k, v in attrs.items() if k in ("action", "act_ms", "bytes", "changed",
                                                                      "error", "boxes", "turn", "tools"))[:60]
        lines.append(f"{s['start'] - t0:6.2f}s {s['ms'] / 1000:6.2f}s {label:<34} |{bar:<{width}}| {note}")
    return "\n".join(lines)

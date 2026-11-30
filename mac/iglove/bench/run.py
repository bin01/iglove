"""Benchmark iglove on real tasks: wall time, success, turns, and where the time goes.

  IGLOVE_BENCH_WIFI="Your Network" IGLOVE_BENCH_IOS=26.1 uv run python bench/run.py [--only id,id] [--repeat N]
      [--label NAME]

Each task starts from the Home Screen. Results are appended to bench/results.jsonl (one line per run; not committed, answers are personal) and
summarised on stdout. Time split per task: tool time (sum of the daemon's step durations) and the rest
(model thinking, claude startup, MCP round trips).
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

from iglove.backend import RemoteBackend

HERE = Path(__file__).parent


# Phone-specific answers come from the environment, e.g. IGLOVE_BENCH_WIFI="My Network" IGLOVE_BENCH_IOS=26.1;
# an expectation whose variable isn't set is skipped (the task then only has to finish).
PLACEHOLDERS = {"{wifi}": "IGLOVE_BENCH_WIFI", "{ios}": "IGLOVE_BENCH_IOS"}


def _expected(values: list[str]) -> list[str]:
    import os

    out = []
    for v in values:
        env = PLACEHOLDERS.get(v)
        if env is None:
            out.append(v)
        elif os.environ.get(env):
            out.append(os.environ[env])
    return out


def check(task: dict, result: str | None) -> bool:
    import re

    text = (result or "").replace("\u202f", " ").replace("\xa0", " ")
    hits = [e in text for e in _expected(task["expect"])]
    ok = any(hits) if task.get("expect_any") else all(hits)
    return ok and all(re.search(p, text) for p in task.get("expect_re", []))


async def run_one(b: RemoteBackend, task: dict, label: str, reuse: bool) -> dict:
    await b.act("go_home", {}, want_shot=False)
    t0 = time.monotonic()
    view = await b.start_task(task["goal"], 0, reuse)
    tid = view["task_id"]
    while view["status"] in ("running", "waiting_approval"):
        if view["status"] == "waiting_approval":  # benchmark tasks are read-only: never approve
            await b.decide(view["approval"]["approval_id"], "deny")
        view = await b.task_status(tid, 30)
    wall = time.monotonic() - t0
    detail = await b.run_detail(tid)
    steps = detail["steps"]
    tool_s = sum((s["ms"] or 0) for s in steps) / 1000
    row = {"label": label, "task": task["id"], "task_id": tid, "ok": check(task, view.get("result")),
           "status": view["status"], "wall_s": round(wall, 1), "tool_s": round(tool_s, 1),
           "other_s": round(wall - tool_s, 1), "steps": len(steps), "turns": view.get("turns"),
           "cost_usd": view.get("cost_usd"), "actions": [s["action"] for s in steps],
           "replayed": any(s["action"] == "replayed" for s in steps),
           "result": view.get("result"), "t": time.time()}
    return row


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--only", help="comma-separated task ids")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--label", default="baseline")
    p.add_argument("--reuse", action="store_true", help="allow replaying recorded routes")
    a = p.parse_args()
    tasks = json.loads((HERE / "tasks.json").read_text())
    if a.only:
        keep = set(a.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]
    b = RemoteBackend(caller="bench")
    out = HERE / "results.jsonl"
    rows = []
    for _ in range(a.repeat):
        for t in tasks:
            row = await run_one(b, t, a.label, a.reuse)
            rows.append(row)
            with out.open("a") as f:
                f.write(json.dumps(row) + "\n")
            print(f"{row['task']:<12} {'OK ' if row['ok'] else 'FAIL'} wall {row['wall_s']:>6}s  tool {row['tool_s']:>5}s  "
                  f"other {row['other_s']:>5}s  steps {row['steps']:>2}  turns {row['turns']}  "
                  f"${row['cost_usd'] or 0:.2f}  | {(row['result'] or '')[:90]}", flush=True)
    ok = [r for r in rows if r["ok"]]
    print(f"\n{a.label}: {len(ok)}/{len(rows)} ok, total wall {sum(r['wall_s'] for r in rows):.0f}s, "
          f"mean {sum(r['wall_s'] for r in rows) / len(rows):.1f}s")


if __name__ == "__main__":
    asyncio.run(main())

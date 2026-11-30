"""Recompile routes from the most recent successful model-driven run of each benchmark goal (no model calls)."""

import json
from pathlib import Path

from iglove import routes
from iglove.store import Store

store = Store()
goals = [t["goal"] for t in json.loads((Path(__file__).parent / "tasks.json").read_text())]
for goal in goals:
    runs = [r for r in store.list_runs(400, kind="task") if r["goal"] == goal and r["status"] == "done"
            and (r["turns"] or 0) > 0]
    if not runs:
        print(f"no model run for {goal[:50]!r}")
        continue
    r = runs[0]
    route = routes.compile_route(goal, r["id"], store.steps(r["id"]), r["result"], store.run_dir(r["id"]))
    if route and route.slots:
        routes.save(route)
        print(f"{goal[:45]:<46} {[s['action'] for s in route.steps]} "
              f"{[(s.token, s.anchor, s.relation) for s in route.slots]}")
    else:
        routes.forget(goal)
        print(f"{goal[:45]:<46} no route")

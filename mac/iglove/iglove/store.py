"""Run history: every task and every direct-control session, its steps, screenshots and outcome.

A run is either a task (a goal handed to the built-in claude -p loop) or a session (direct tool calls from one
caller; a new session starts after SESSION_IDLE_S of quiet). Screenshots and transcripts live in RUNS/<id>/.
"""

import json
import sqlite3
import time
import uuid
from pathlib import Path

from . import config

SESSION_IDLE_S = 600

SCHEMA = """
create table if not exists runs (
  id text primary key, kind text not null, goal text, caller text, status text not null,
  started real not null, ended real, result text, turns integer, cost_usd real, last_activity real not null
);
create table if not exists steps (
  run_id text not null, t real not null, action text not null, args text, shot text, ms integer, error text
);
create table if not exists approvals (
  id text primary key, run_id text, question text not null, status text not null, created real not null,
  decided real, decided_by text
);
create index if not exists steps_run on steps(run_id, t);
"""


def new_id(prefix: str) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"


class Store:
    def __init__(self, db: Path = config.DB, runs: Path = config.RUNS):
        self.runs_dir = runs
        runs.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Runs that were active when the daemon last stopped can never finish now.
        self.db.execute("update runs set status='interrupted', ended=? where status in ('running','waiting_approval')",
                        (time.time(),))
        self.db.execute("update approvals set status='expired', decided=? where status='pending'", (time.time(),))

    def run_dir(self, run_id: str) -> Path:
        d = self.runs_dir / run_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # runs
    def create_run(self, kind: str, caller: str, goal: str | None = None) -> str:
        run_id = new_id("task" if kind == "task" else "session")
        now = time.time()
        self.db.execute("insert into runs (id, kind, goal, caller, status, started, last_activity) values (?,?,?,?,?,?,?)",
                        (run_id, kind, goal, caller, "running", now, now))
        self.run_dir(run_id)
        return run_id

    def session_for(self, caller: str) -> str:
        """The caller's open session, or a new one after SESSION_IDLE_S of quiet."""
        row = self.db.execute("select id, last_activity from runs where kind='session' and caller=? and status='running' "
                              "order by started desc limit 1", (caller,)).fetchone()
        if row and time.time() - row["last_activity"] < SESSION_IDLE_S:
            return row["id"]
        if row:
            self.finish_run(row["id"], "done")
        return self.create_run("session", caller)

    def update_run(self, run_id: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"update runs set {cols} where id=?", (*fields.values(), run_id))

    def finish_run(self, run_id: str, status: str, result: str | None = None, **extra) -> None:
        self.update_run(run_id, status=status, ended=time.time(), **({"result": result} if result else {}), **extra)

    def get_run(self, run_id: str) -> dict | None:
        row = self.db.execute("select * from runs where id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 20, kind: str | None = None) -> list[dict]:
        q = "select * from runs" + (" where kind=?" if kind else "") + " order by started desc limit ?"
        return [dict(r) for r in self.db.execute(q, (kind, limit) if kind else (limit,))]

    # steps
    def add_step(self, run_id: str, action: str, args: dict | None = None, shot: bytes | None = None,
                 ms: int | None = None, error: str | None = None) -> None:
        now = time.time()
        shot_name = None
        if shot is not None:
            n = self.db.execute("select count(*) from steps where run_id=? and shot is not null", (run_id,)).fetchone()[0]
            shot_name = f"shot-{n + 1:03d}.jpg"
            (self.run_dir(run_id) / shot_name).write_bytes(shot)
        self.db.execute("insert into steps (run_id, t, action, args, shot, ms, error) values (?,?,?,?,?,?,?)",
                        (run_id, now, action, json.dumps(args or {}), shot_name, ms, error))
        self.db.execute("update runs set last_activity=? where id=?", (now, run_id))

    def steps(self, run_id: str) -> list[dict]:
        rows = self.db.execute("select * from steps where run_id=? order by t", (run_id,))
        return [{**dict(r), "args": json.loads(r["args"] or "{}")} for r in rows]

    # approvals
    def create_approval(self, run_id: str | None, question: str) -> str:
        aid = new_id("ask")
        self.db.execute("insert into approvals (id, run_id, question, status, created) values (?,?,?,?,?)",
                        (aid, run_id, question, "pending", time.time()))
        return aid

    def decide_approval(self, aid: str, status: str, by: str) -> bool:
        cur = self.db.execute("update approvals set status=?, decided=?, decided_by=? where id=? and status='pending'",
                              (status, time.time(), by, aid))
        return cur.rowcount == 1

    def get_approval(self, aid: str) -> dict | None:
        row = self.db.execute("select * from approvals where id=?", (aid,)).fetchone()
        return dict(row) if row else None

    def pending_approvals(self, run_id: str | None = None) -> list[dict]:
        q = "select * from approvals where status='pending'" + (" and run_id=?" if run_id else "") + " order by created"
        return [dict(r) for r in self.db.execute(q, (run_id,) if run_id else ())]

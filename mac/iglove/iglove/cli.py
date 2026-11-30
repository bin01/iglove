"""`iglove`: drive the user's iPhone from any shell or agent.

  iglove mcp                    MCP server over stdio (add this command to any agent)
  iglove serve                  the daemon (started on demand; `iglove install` runs it at login)
  iglove status | screenshot [FILE] | tap X Y | swipe X1 Y1 X2 Y2 | scroll X Y | type TEXT | key COMBO
  iglove home | back | open APP | do "GOAL" | task ID | stop ID | approve ID | deny ID | runs | show ID
"""

import argparse
import asyncio
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import config
from .backend import IPhoneError, RemoteBackend

LABEL = "com.iglove.daemon"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _print(obj, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, indent=2, default=str))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if v not in (None, "", [], {}):
                print(f"{k}: {v if not isinstance(v, (dict, list)) else json.dumps(v)}")
    else:
        print(obj)


def _ts(t: float | None) -> str:
    return datetime.fromtimestamp(t).strftime("%m-%d %H:%M:%S") if t else "-"


async def _act(b: RemoteBackend, a: argparse.Namespace, action: str, args: dict) -> int:
    result, shot = await b.act(action, args, want_shot=bool(a.shot))
    out = {"result": result}
    if shot and a.shot:
        Path(a.shot).write_bytes(shot.jpeg)
        out["screenshot"] = a.shot
        out["size"] = f"{shot.width}x{shot.height}"
    _print(out, a.json)
    return 0


async def _do(b: RemoteBackend, a: argparse.Namespace) -> int:
    view = await b.start_task(a.goal, 0, not a.fresh)
    tid = view["task_id"]
    if a.no_wait:
        _print(view, a.json)
        return 0
    if not a.json:
        print(f"task {tid}: {a.goal}")
    last = ""
    while True:
        view = await b.task_status(tid, 5)
        msg = view.get("last_message") or ""
        if msg and msg != last and not a.json:
            print(f"  … {msg}")
            last = msg
        if view["status"] == "waiting_approval":
            q = view["approval"]
            if sys.stdin.isatty() and not a.json:
                ans = input(f"  APPROVE? {q['question']} [y/N] ").strip().lower()
                await b.decide(q["approval_id"], "approve" if ans in ("y", "yes") else "deny")
                continue
            _print(view, a.json)
            return 3
        if view["status"] not in ("running", "waiting_approval"):
            _print(view, a.json) if a.json else print(f"[{view['status']}] {view.get('result') or ''}".rstrip())
            return 0 if view["status"] == "done" else 1


def _setup(a: argparse.Namespace) -> int:
    from . import setup

    rc = setup.run(a.stick, a.no_stick)
    print()
    if a.shortcut:
        setup.build_shortcut()
    if a.claude_code:
        setup.connect_claude_code(shutil.which("iglove") or sys.argv[0])
    if not a.no_daemon and _install() != 0:
        return 1
    print("\nnext:")
    if not a.shortcut:
        print("  iglove setup --shortcut      optional: much faster battery / Wi-Fi / iOS version questions")
    if not a.claude_code:
        print("  iglove setup --claude-code   connect Claude Code (other agents: README, 'Use it from an agent')")
    print("  iglove status                is the phone ready?")
    print('  iglove do "What iOS version is this iPhone on?"')
    return rc


def _install() -> int:
    exe = shutil.which("iglove") or sys.argv[0]
    # launchd starts with a bare PATH: tasks need `claude`, iPhone Mirroring needs `cua-driver`, the shortcut `uv`.
    found = [shutil.which(t) for t in ("claude", "cua-driver", "uv")]
    dirs = [str(Path(f).parent) for f in found if f] + ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    path = os.pathsep.join(dict.fromkeys(dirs))
    config.ensure_home()
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    plist = {"Label": LABEL, "ProgramArguments": [exe, "serve"], "RunAtLoad": True, "KeepAlive": True,
             "EnvironmentVariables": {"PATH": path, "HOME": str(Path.home())},
             "StandardOutPath": str(config.LOG), "StandardErrorPath": str(config.LOG), "ProcessType": "Background"}
    PLIST.write_bytes(plistlib.dumps(plist))
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True, check=False)
    # A daemon started on demand would hold the port; stop it so launchd's copy can bind.
    subprocess.run(["pkill", "-f", "iglove.cli serve"], capture_output=True, check=False)
    time.sleep(0.5)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        print(f"launchctl bootstrap failed: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"installed {PLIST}; the daemon runs at login and restarts if it stops (log: {config.LOG})")
    return 0


def _uninstall() -> int:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, check=False)
    PLIST.unlink(missing_ok=True)
    print("removed the login daemon")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="iglove", description="Drive an iPhone from agents, through a USB stick or iPhone Mirroring.")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mcp", help="MCP server over stdio")
    m.add_argument("--task", help=argparse.SUPPRESS)
    s = sub.add_parser("serve", help="run the daemon in the foreground")
    s.add_argument("--host", default=config.DAEMON_HOST)
    s.add_argument("--port", type=int, default=config.DAEMON_PORT)
    su = sub.add_parser("setup", help="check what iglove needs, save the stick's address, start the daemon")
    su.add_argument("--stick", metavar="URL", help="the stick's address, e.g. http://192.168.1.50:7310")
    su.add_argument("--no-stick", action="store_true", help="forget the stick: use iPhone Mirroring only")
    su.add_argument("--shortcut", action="store_true",
                    help="build the iglove-show shortcut and open it in Shortcuts (faster phone-info questions)")
    su.add_argument("--claude-code", action="store_true", help="add the iglove MCP server and skill to Claude Code")
    su.add_argument("--no-daemon", action="store_true", help="don't (re)start the login daemon")
    sub.add_parser("install", help="run the daemon at login (launchd)")
    sub.add_parser("uninstall", help="stop running the daemon at login")
    sub.add_parser("status", help="is the phone ready to drive?")
    sc = sub.add_parser("screenshot", help="save the current screen")
    sc.add_argument("out", nargs="?", default="iglove.jpg")

    def action(name, help_, *pos, **opts):
        ap = sub.add_parser(name, help=help_)
        for n, t in pos:
            ap.add_argument(n, type=t)
        for n, (t, d) in opts.items():
            ap.add_argument(f"--{n}", type=t, default=d)
        ap.add_argument("--shot", metavar="FILE", help="save the screen after the action to FILE")
        return ap

    action("tap", "tap at pixel X Y of the latest screenshot", ("x", int), ("y", int))
    action("double-tap", "double tap", ("x", int), ("y", int))
    action("long-press", "touch and hold", ("x", int), ("y", int), ms=(int, 700))
    sw = action("swipe", "drag from X1 Y1 to X2 Y2", ("x1", int), ("y1", int), ("x2", int), ("y2", int))
    sw.add_argument("--fast", action="store_true")
    action("scroll", "scroll content under X Y", ("x", int), ("y", int), direction=(str, "down"), amount=(int, 3))
    action("type", "type into the focused field", ("text", str))
    action("key", "press a key or combo, e.g. Return, cmd+a", ("combo", str))
    action("home", "go to the Home Screen")
    action("back", "go back one screen")
    action("open", "open an app by name", ("name", str))
    action("wait", "wait SECONDS", ("seconds", float))
    sp = action("spotlight", "Spotlight search; opens the top result unless --no-open", ("query", str))
    sp.add_argument("--no-open", action="store_true")
    action("tap-text", "tap the on-screen text", ("text", str), nth=(int, 0))
    action("settings", "open a Settings page by name", ("page", str))
    sub.add_parser("text", help="the screen as recognised text with positions")
    sub.add_parser("info", help="battery, Wi-Fi network, iOS version and model (via the iglove-show shortcut)")
    d = sub.add_parser("do", help="hand a whole goal to the built-in agent")
    d.add_argument("goal")
    d.add_argument("--no-wait", action="store_true", help="return the task id at once")
    d.add_argument("--fresh", action="store_true", help="don't replay a recorded route; run with the model")
    t = sub.add_parser("task", help="a task's state")
    t.add_argument("id")
    t.add_argument("--wait", type=float, default=0)
    for name in ("stop", "approve", "deny", "show"):
        sub.add_parser(name).add_argument("id")
    sub.add_parser("approvals", help="pending approvals")
    ka = sub.add_parser("keep-awake", help="nudge the pointer when idle so the phone doesn't auto-lock")
    ka.add_argument("state", nargs="?", choices=["on", "off"])
    ka.add_argument("--idle", type=int, help="seconds of no activity before a nudge (default 60)")
    bk = sub.add_parser("backend", help="how iglove reaches the phone: auto (the stick when it's ready, else macOS "
                                         "iPhone Mirroring), stick, or mirror; restarts the daemon")
    bk.add_argument("which", nargs="?", choices=["auto", "stick", "mirror"])
    tr = sub.add_parser("trace", help="where a run's time went: waterfall and totals (latest task by default)")
    tr.add_argument("id", nargs="?")
    tr.add_argument("--summary", type=int, metavar="N", help="totals over the last N tasks instead")
    r = sub.add_parser("runs", help="recent tasks and sessions")
    r.add_argument("--limit", type=int, default=15)
    return p


ACTIONS = {"tap": ("tap", lambda a: {"x": a.x, "y": a.y}),
           "double-tap": ("double_tap", lambda a: {"x": a.x, "y": a.y}),
           "long-press": ("long_press", lambda a: {"x": a.x, "y": a.y, "ms": a.ms}),
           "swipe": ("swipe", lambda a: {"x1": a.x1, "y1": a.y1, "x2": a.x2, "y2": a.y2, "fast": a.fast}),
           "scroll": ("scroll", lambda a: {"x": a.x, "y": a.y, "direction": a.direction, "amount": a.amount}),
           "type": ("type_text", lambda a: {"text": a.text}),
           "key": ("press_key", lambda a: {"combo": a.combo}),
           "home": ("go_home", lambda a: {}), "back": ("go_back", lambda a: {}),
           "open": ("open_app", lambda a: {"name": a.name}), "wait": ("wait", lambda a: {"seconds": a.seconds}),
           "spotlight": ("spotlight", lambda a: {"query": a.query, "open": not a.no_open}),
           "tap-text": ("tap_text", lambda a: {"text": a.text, "nth": a.nth}),
           "settings": ("settings_page", lambda a: {"page": a.page})}


async def run(a: argparse.Namespace) -> int:
    b = RemoteBackend(caller="cli")
    if a.cmd == "status":
        h = await b.health()
        _print(h, a.json)
        return 0 if h.get("ok") else 2
    if a.cmd == "screenshot":
        s = await b.screenshot()
        Path(a.out).write_bytes(s.jpeg)
        _print({"screenshot": a.out, "size": f"{s.width}x{s.height}", "frame_age_ms": s.frame_age_ms}, a.json)
        return 0
    if a.cmd == "info":
        result, _ = await b.act("phone_info", {}, want_shot=False)
        print(result)
        return 0
    if a.cmd == "text":
        print(await b.screen_text())
        return 0
    if a.cmd in ACTIONS:
        name, args = ACTIONS[a.cmd]
        return await _act(b, a, name, args(a))
    if a.cmd == "do":
        return await _do(b, a)
    if a.cmd == "task":
        _print(await b.task_status(a.id, a.wait), a.json)
    elif a.cmd == "stop":
        _print(await b.stop_task(a.id), a.json)
    elif a.cmd in ("approve", "deny"):
        _print(await b.decide(a.id, a.cmd), a.json)
    elif a.cmd == "keep-awake":
        changes: dict = {}
        if a.state:
            changes["keep_awake"] = a.state == "on"
        if a.idle:
            changes["keep_awake_idle_s"] = a.idle
        _print(await b.settings(**changes), a.json)
    elif a.cmd == "approvals":
        pending = await b.pending_approvals()
        if a.json:
            _print(pending, True)
        for p in pending:
            print(f"{p['id']}  task {p['run_id']}: {p['question']}")
        if not pending and not a.json:
            print("no pending approvals")
    elif a.cmd == "backend":
        if a.which:
            await b.settings(backend=a.which)
            await asyncio.to_thread(subprocess.run, ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LABEL}"],
                                    capture_output=True, check=False)
            print(f"backend: {a.which} (daemon restarted)")
        else:
            h = await b.health()
            print(f"backend: {(await b.settings()).get('backend', 'auto')} (now using: {h.get('transport', '?')})")
    elif a.cmd == "trace":
        from . import trace

        rows = await b.runs(200)
        tasks = [r for r in rows if r["kind"] == "task"]
        if a.summary:
            tot: dict[str, float] = {}
            wall = 0.0
            for r in tasks[:a.summary]:
                for k, v in trace.breakdown(trace.load(r["id"])).items():
                    tot[k] = tot.get(k, 0.0) + v
                wall += (r["ended"] or r["started"]) - r["started"]
            print(f"last {min(a.summary, len(tasks))} tasks, {wall:.1f} s wall in total")
            for k, v in sorted(tot.items(), key=lambda kv: -kv[1]):
                print(f"  {k:<14} {v / 1000:8.1f} s")
            return 0
        tid = a.id or (tasks[0]["id"] if tasks else None)
        spans = trace.load(tid) if tid else []
        if not spans:
            print(f"no trace for {tid}")
            return 1
        print(f"trace {tid}")
        print(trace.waterfall(spans))
        print("\ntotals (tool contains stick, network, frame and ocr):")
        for k, v in sorted(trace.breakdown(spans).items(), key=lambda kv: -kv[1]):
            print(f"  {k:<14} {v / 1000:7.2f} s")
    elif a.cmd == "runs":
        rows = await b.runs(a.limit)
        if a.json:
            _print(rows, True)
        else:
            for r in rows:
                what = r["goal"] or f"direct control by {r['caller']}"
                print(f"{r['id']}  {_ts(r['started'])}  {r['status']:<9} {what}")
    elif a.cmd == "show":
        d = await b.run_detail(a.id)
        if a.json:
            _print(d, True)
        else:
            print(f"{d['id']} [{d['status']}] {d['goal'] or 'direct control by ' + str(d['caller'])}")
            print(f"files: {d['dir']}")
            for s in d["steps"]:
                extra = f" -> {s['shot']}" if s["shot"] else ""
                err = f"  ERROR {s['error']}" if s["error"] else ""
                print(f"  {_ts(s['t'])} {s['action']} {json.dumps(s['args'])}{extra}{err}")
            if d.get("result"):
                print(f"result: {d['result']}")
    return 0


def main() -> None:
    a = parser().parse_args()
    if a.cmd == "serve":
        from .daemon import serve
        serve(a.host, a.port)
        return
    if a.cmd == "mcp":
        import logging

        from .tools import build_server

        logging.getLogger("httpx").setLevel(logging.WARNING)
        backend = RemoteBackend(caller="mcp", task_id=a.task)
        build_server(backend, task_mode=bool(a.task), default_caller="task" if a.task else "mcp").run("stdio")
        return
    if a.cmd == "setup":
        sys.exit(_setup(a))
    if a.cmd == "install":
        sys.exit(_install())
    if a.cmd == "uninstall":
        sys.exit(_uninstall())
    try:
        sys.exit(asyncio.run(run(a)))
    except IPhoneError as e:
        if a.json:
            print(json.dumps({"error": str(e), "code": e.code}))
        else:
            print(f"iglove: {e}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

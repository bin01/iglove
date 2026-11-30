# iPhone agent system: plan

> Renamed 2026-11-29: the command, MCP server and skill are all called **iglove** (`iglove mcp`, `iglove serve`, `~/.iglove`). Code is in `mac/iglove`. Older `iphone` names below mean the same things.

Goal: any agent can drive the iPhone through the OpenStick without extra setup. That includes a voice agent on Hermes, Claude Code, Codex and scripts. The design follows the pattern the user's other tools already use (`cua-driver mcp`, `browse mcp`): one command on the PATH with an `mcp` subcommand, plus a skill that explains it.

## Parts

```
 any agent ──MCP (stdio: `iphone mcp`)──┐
 remote agent ──MCP (HTTP /mcp)─────────┤
 scripts, shells ──CLI (`iphone ...`)───┼──> iphoned (Mac, launchd, 127.0.0.1:7320) ──HTTP + token──> stick (iad + UxPlay) ──USB HID / AirPlay──> iPhone
 voice agent  ──skill (SKILL.md)─────────┘        │
                                                 ├─ task runner: claude -p with the same tools + request_approval
                                                 ├─ health monitor, device lock, approvals, run history (SQLite + files)
                                                 └─ macOS notifications for approvals
```

1. **`iphoned` daemon on the Mac.** It runs under launchd and is the only process that talks to the stick.
   - **Device lock:** one controller at a time. A running task holds the device; any other caller gets "busy: task <id>".
   - **Health:** it checks the stick's status every few seconds. Each failure gets one clear message:
     - "stick unreachable"
     - "stick not plugged into the iPhone"
     - "Screen Mirroring is off"
     - "phone is locked or the screen is off": the mirror has stopped updating, and input from the stick does not wake the phone (tested 2026-11-29).
   - **Settle wait:** after each action it waits until the screen stops changing, instead of a fixed pause. UxPlay only writes a frame when the screen changes, so a frame older than about 300 ms means the screen has settled. This replaces the fixed pauses.
   - **Approvals:** a task can ask for approval. The approval request shows in the task's status, so a voice agent can read the question aloud and call `approve` or `deny`, and the Mac also shows a notification. A request times out as denied.
   - **History:** every task and every direct action session is recorded: the goal, each step, the screenshots, the result and the time taken.
2. **`iphone` command**, installed on the PATH with `uv tool install`.
   - `iphone mcp`: an MCP server over stdio. It's a thin client of the daemon.
   - `iphone serve`: the daemon itself. It also serves MCP over HTTP at `/mcp`, for agents that connect by URL.
   - Direct commands for any shell-capable agent, all with a `--json` option:
     - `status`, `screenshot [file]`
     - `tap X Y`, `swipe`, `scroll`, `type`, `key`
     - `home`, `back`, `open APP`
     - `do "goal" [--wait]`, `task ID`, `stop ID`
     - `approve ID`, `deny ID`
     - `runs`, `show ID`
3. **Tools, the same over MCP and the CLI.**
   - **Step by step:** the calling agent decides each step.
     - `screenshot`
     - `tap`, `double_tap`, `long_press`
     - `swipe`, `scroll`
     - `type_text`, `press_key`
     - `go_home`, `go_back`, `open_app`
     - `wait`
     - Actions can return the new screenshot straight away, which saves a round trip.
   - **Whole task:** for agents that would rather hand the job off.
     - `run_task(goal, wait?)` returns a task id straight away. With `wait`, it blocks until the task finishes or needs approval.
     - `task_status(id)` returns progress, any pending approval question, and the result.
     - `stop_task(id)`
     - `approve(id)`, `deny(id)`
4. **Skill (`SKILL.md`).** It says when to use step-by-step tools and when to hand off a whole task, plus the rules: ask before risky actions, never enter a passcode, coordinates come from the last screenshot. It's installed where Claude Code, Codex and Hermes look for skills.
5. **Stick changes.**
   - **Token on the stick's API:** today anyone on the home Wi-Fi can send it taps. It gets a token, kept in a root-only file.
   - **Home and Back made reliable:** the consumer Home key does nothing in Control Center, so other routes get tested.

## Safety: ask first
- In a whole task, the inner Claude must call `request_approval(action, reason)` before anything that pays, buys, sends a message or post, deletes, changes a setting or account, or shares data. It waits for the answer.
- This rule is enforced by the prompt, not by code. A single tap gives no hint of what it does, so code can't classify it.
- In step-by-step mode the calling agent decides. The tool descriptions and the skill say it must ask the user first.
- It never types a passcode or password, and never unlocks the phone.
- The stick API needs a token. The daemon and HTTP MCP listen only on 127.0.0.1 unless configured otherwise.

## Reliability
- Every error gets a cause and a fix the agent can act on or read aloud.
- Recover after a stick reboot or a mirroring drop: retry with backoff, and say what's needed.
- Locked or sleeping phone: detect it and report it. Recommended: Auto-Lock set to Never while the phone is docked.
- Find a Home that works: AC Home inside apps, the AssistiveTouch menu, or a swipe up from the home bar. Do the same for Back: an edge swipe, or a keyboard shortcut.

## Speed
- Wait for the screen to settle instead of using fixed pauses.
- Return the screenshot with each action.
- Send screenshots at 1280 px tall. Taps move straight to the point; drags keep their steps.
- Use `open_app` (one tool call doing Spotlight search) instead of several taps.

## Richer actions
- `open_app(name)`
- `go_back`
- `scroll` with an amount
- `long_press`
- `swipe` with speed
- `press_key` combinations
- `type_text`: US-keyboard ASCII only. Other characters fail with a clear message; a workaround is to be looked at later.

## Task history
- SQLite in `~/.iphone-agent/runs.db`, plus a folder per run with screenshots, `steps.jsonl` and the transcript.
- `iphone runs` and `iphone show ID`, plus `list_runs` over MCP.

## Hooking up agents (needs the user's OK; these edit the user's own config files)
- **Hermes:** add `mcp_servers.iphone: {command: iphone, args: [mcp]}` to `~/.hermes/config.yaml` and install the skill.
- **Claude Code:** `claude mcp add -s user iphone -- iphone mcp`, plus the skill in `~/.claude/skills/iphone`.
- **Codex:** add `[mcp_servers.iphone]` to `~/.codex/config.toml`.
- **Other agents:** the same command, or `http://127.0.0.1:7320/mcp`.

## Build order
1. Stick token, and deploy it.
2. Mac package: the daemon (device, health, lock, settle wait, history), the tool layer, stdio and HTTP MCP, and the CLI.
3. Task runner with approvals and notifications.
4. Phone experiments for Home and Back, then `open_app`.
5. Skill, launchd setup, and registering with agents once the user approves.
6. Tests:
   - unit tests;
   - an end-to-end task through each front end: CLI, Claude Code MCP, Hermes;
   - an approval round trip;
   - recovery from a stick replug and from a locked phone.

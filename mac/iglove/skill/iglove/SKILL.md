---
name: iglove
description: Drive the user's real iPhone (tap, type, swipe, open apps, read the screen) through a USB stick or macOS iPhone Mirroring, or hand it a whole goal. Use when the user asks you to do something on their phone, check something in an iPhone app, or when a task needs an app that only exists on the phone.
---

# iPhone

The user's iPhone is connected to this Mac, either through a small USB stick (its mouse and keyboard through AssistiveTouch, with the screen arriving over Screen Mirroring) or through macOS iPhone Mirroring. Everything goes through one local service, so use whichever entry point you have:

- **MCP tools** (server `iglove`, command `iglove mcp`, or `http://127.0.0.1:7320/mcp`). Prefer these.
- **The `iglove` CLI** for any shell. Add `--json` for machine-readable output.

## First: check the phone is ready

Call `status` (or run `iglove status`). If `ok` is false, read `message` to the user and stop. It says exactly what to do:

| code | what the user must do |
|---|---|
| `asleep` | Unlock the phone. Never enter a passcode yourself. |
| `no_mirror` | Control Center → Screen Mirroring → iGlove (the code is in the message). Or, without the stick: open iPhone Mirroring on the Mac and lock the phone; iglove falls back to it (`iglove backend auto`), but it takes the Mac's focus and pointer while it runs. |
| `no_mirror_window` | Open the iPhone Mirroring app on the Mac and lock the phone. |
| `no_stick` | No stick is set up: use iPhone Mirroring (`iglove backend mirror`) or set the stick up (`iglove setup --stick ...`). |
| `not_plugged` | Plug the stick into the iPhone and turn on AssistiveTouch. |
| `stick_unreachable` | Make sure the stick is powered and on Wi-Fi. |
| `busy` | Another task is running. Wait (`task_status`) or stop it (`stop_task`). |

## Two ways to work

**1. Hand off the whole goal.** This is best for voice agents and multi-step chores.
- Call `run_task(goal="Open Settings and turn on Dark Mode", wait_s=60)` (CLI: `iglove do "..."`).
- It returns a state:
  - `done`: read `result` to the user. It is written to be spoken.
  - `running`: call `task_status(task_id, wait_s=30)` again (the reply has `task_id`). You can tell the user what `last_message` says.
  - `waiting_approval`: read `approval.question` to the user word for word.
    - If they clearly say yes, call `approve(approval_id)` with `approval.approval_id`. Otherwise call `deny(approval_id)`.
    - Then keep polling `task_status`.
    - Unanswered approvals time out as denied after 10 minutes.

**2. Step by step.** Use this when you need to see and decide yourself, for example to read information out of an app.
- `screenshot` first. All x/y are **pixels of the latest screenshot** (about 589x1280).
- Actions return the screen after it settles, so you rarely need a separate `screenshot`:
  - `tap`, `double_tap`, `long_press`, `swipe(fast)`, `scroll(direction, amount)`
  - `type_text` (tap the field first; US-keyboard ASCII only)
  - `press_key("Return")`
  - `open_app(name)`, `go_home`, `go_back`, `wait`
- CLI equivalents: `iglove screenshot shot.jpg`, `iglove tap 294 640 --shot after.jpg`, `iglove open Settings`, `iglove type "hello"`.

## Rules

- **Ask the user first** before anything that pays or buys, sends a message, email or post, deletes data, changes a setting or account, or shares information. In step-by-step mode that's your job. In `run_task` the task asks through `approval`.
- Never type passcodes, passwords or one-time codes, and never try to unlock the phone.
- Only one controller at a time. Don't use step-by-step tools while a task is running.
- Screens can be private. Describe only what the task needs.
- `list_runs` (CLI `iglove runs`, `iglove show ID`) shows past tasks and sessions with screenshots, if the user asks what happened.

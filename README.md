# iglove

**iglove** lets agents drive a real iPhone: Claude Code, Codex, a voice agent, or a shell script. Give it a goal ("What's my battery health?") or drive it step by step (screenshot, tap, type, swipe). It reads the screen with on-device text recognition and asks before anything risky.

There are two ways to reach the phone, and iglove picks automatically:

| | **iPhone Mirroring** (no hardware) | **USB stick** (recommended for regular use) |
|---|---|---|
| What you need | A Mac on macOS 15+ with iPhone Mirroring, and [cua-driver](https://github.com/trycua/cua) | An OpenStick 4G dongle (UZ801, MSM8916) running Debian, a USB-C to USB-A adapter |
| How it works | Drives the macOS iPhone Mirroring window | The stick is a USB mouse and keyboard for the phone (AssistiveTouch) and receives its screen over Screen Mirroring |
| Speed (6-task benchmark) | 254–318 s | 167–292 s |
| While it runs | Takes the Mac's pointer and focus for each tap | Leaves the Mac alone |
| Phone state | Locked (that's how iPhone Mirroring works) | Unlocked and mirroring to "iGlove" |

The default backend, `auto`, uses the stick when it's ready and iPhone Mirroring otherwise.

Based on [ESP32 iPhone Agent](https://github.com/onehumanbeing/esp32-iphone-agent) by Henry Yuan (MIT). The HID report descriptors, the command protocol and its timings come from its firmware. Public demos or posts of this work should credit that project too.

## Quick start (Mac only, about 10 minutes)

You need: a Mac on macOS 15 or later (26+ to also use Apple's on-device model), an iPhone signed in to the same Apple Account, [uv](https://docs.astral.sh/uv/), and [Claude Code](https://claude.com/claude-code) installed and signed in (tasks run `claude -p`; no API key is needed).

1. **Set up iPhone Mirroring.** Open the iPhone Mirroring app on the Mac and follow its prompts. When it shows your phone's screen, lock the phone.
2. **Install cua-driver,** which lets iglove click in the iPhone Mirroring window. Follow [its install guide](https://github.com/trycua/cua), then run `cua-driver permissions grant` and allow Accessibility and Screen Recording.
3. **Install iglove:**
   ```sh
   git clone https://github.com/bin01/iglove.git && cd iglove
   uv tool install -e mac/iglove        # puts `iglove` on your PATH
   iglove setup --shortcut --claude-code
   ```
   `iglove setup` checks everything above, starts the iglove daemon at login, and tells you what's missing. `--shortcut` adds a small Shortcut that makes battery, Wi-Fi and iOS-version questions much faster (click **Add Shortcut** when Shortcuts opens). `--claude-code` connects Claude Code.
4. **Try it:**
   ```sh
   iglove status
   iglove do "What iOS version is this iPhone on?"
   ```
   Or ask Claude Code: "Using my iPhone, check my battery health."

While a task runs through iPhone Mirroring, iglove brings the window forward for each tap and moves your pointer, so leave the Mac alone until it finishes.

## With the USB stick

The stick is faster and leaves your Mac free. Setting it up means flashing a cheap 4G dongle with Debian; see **[docs/stick.md](docs/stick.md)**. Once it's on your Wi-Fi:

```sh
HOST=user@STICK-ADDRESS stick/deploy.sh      # installs the stick side; prints its Screen Mirroring code
iglove setup --stick STICK-ADDRESS
```

Then on the phone: AssistiveTouch on, plug the stick in, and Control Center › Screen Mirroring › iGlove.

## Use it

```sh
iglove status                                  # ready? if not, what to do
iglove do "Open Settings and go to Wi-Fi"      # hand off a goal (asks before risky steps)
iglove screenshot shot.jpg                     # the current screen
iglove tap 294 640                             # pixels of the latest screenshot
iglove tap-text "General" | open Settings | home | back | type "hi" | key Return
iglove text                                    # the screen's text, with positions
iglove runs | show ID | trace ID               # history, screenshots, where the time went
iglove approvals | approve ID | deny ID
iglove backend auto|stick|mirror               # how iglove reaches the phone
```

### From an agent

iglove is an MCP server. Claude Code: `iglove setup --claude-code` (or `claude mcp add -s user iglove -- iglove mcp`). Other agents: add an MCP server with the command `iglove mcp` (stdio), or point an HTTP MCP client at `http://127.0.0.1:7320/mcp`. The skill at [mac/iglove/skill/iglove/SKILL.md](mac/iglove/skill/iglove/SKILL.md) tells an agent how to use it well; copy it wherever your agent loads skills.

Tools: `status`, `screenshot`, `screen_text`, `tap`, `tap_text`, `double_tap`, `long_press`, `swipe`, `scroll`, `type_text`, `press_key`, `open_app`, `spotlight`, `settings_page`, `phone_info`, `go_home`, `go_back`, `wait`, `do_steps`, `run_task`, `task_status`, `stop_task`, `approve`, `deny`, `list_runs`.

## How it works

```
any agent ── MCP stdio (`iglove mcp`) ─┐
remote agent ── MCP HTTP (/mcp) ───────┤                              ┌─▶ stick (USB mouse/keyboard + AirPlay receiver)
shell / scripts ── `iglove` CLI ───────┼─▶ iglove daemon (Mac, :7320) ┤
                                       │   tasks, approvals, history, └─▶ iPhone Mirroring window (cua-driver)
                                       │   text recognition, one driver at a time
```

A task first tries a plan it has used before, then one planning call to Claude carried out locally, and only then a step-by-step Claude loop. Text recognition is Apple Vision on the Mac; small judgement calls can use Apple's on-device model. Nothing about the phone's screen leaves the Mac except what Claude sees during a task. Details: [docs/design.md](docs/design.md), [docs/performance.md](docs/performance.md).

## Safety

- A task must get your approval (`iglove approve`/`deny`, or through your agent) before it pays, buys, sends, deletes, or changes settings or accounts. This rule is in the task's instructions; code can't enforce it, because a tap doesn't reveal what it does. Watch the phone the first few times.
- iglove never types passcodes or passwords.
- The daemon listens only on 127.0.0.1. The stick's API needs a token that only your Mac has; its Screen Mirroring code is random per stick.
- Run history (`~/.iglove/runs`) keeps screenshots of the phone. Delete it when you don't need it.

## Troubleshooting

| `iglove status` says | Do this |
|---|---|
| `no_mirror_window` | Open the iPhone Mirroring app and lock the phone. |
| `no_stick` | No stick is set up: use iPhone Mirroring, or `iglove setup --stick ADDRESS`. |
| `no_mirror` | On the phone: Control Center › Screen Mirroring › iGlove (the code is in the message). |
| `asleep` / `locked` | Unlock the phone. For the stick, set Auto-Lock to Never while docked (Low Power Mode forces 30 s). |
| `not_plugged` | Plug the stick into the phone and turn on AssistiveTouch. |
| `stick_unreachable` | Is the stick powered and on Wi-Fi? `iglove setup` checks it. |

Logs: `~/.iglove/iglove.log`. `iglove setup` re-checks everything and is safe to run again.

## Development

```sh
(cd mac/iglove && uv run pytest && uv run ruff check . && uv run pyright iglove)
(cd stick/iad && uv run pytest && uv run ruff check .)
```

The benchmark (`mac/iglove/bench/run.py`) runs six read-only tasks on a real phone. Background and measurements: [docs/research.md](docs/research.md) (why this stick's Bluetooth radio is dead), [docs/poc-log.md](docs/poc-log.md), [docs/performance.md](docs/performance.md).

## Licence

MIT, see [LICENSE](LICENSE). It includes parts of ESP32 iPhone Agent (MIT, Copyright (c) 2026 Henry Yuan). UxPlay (GPL-3) runs on the stick as a separate program; none of its code is included here.

# iglove speed brief (for advisors)

## What iglove is
iglove lets AI agents drive a real iPhone 17 Pro (iOS 27.2.1, unjailbroken, no developer mode). Code is in this repo:
`mac/iglove`, `stick/iad`. Measurements are in `performance.md` and `poc-log.md`.

- **Hands:** an OpenStick, a $10 Qualcomm MSM8916 4G USB dongle running Debian, is plugged into the iPhone's USB-C port. It acts as a USB HID absolute mouse plus keyboard, and AssistiveTouch turns the mouse into touches. Its Bluetooth radio is dead, so USB is the only input path.
- **Eyes:** the iPhone mirrors its screen over AirPlay to UxPlay running on the stick.
  - Frames are scaled on the stick to 589x1280 JPEG (about 56 KB) at 10 fps.
  - The stick's Wi-Fi is 2.4 GHz only, with frequent beacon loss, and is pinned to one mesh node.
- **Brain:** a Mac daemon. It runs:
  - MCP over stdio and HTTP, plus a CLI;
  - Apple Vision OCR on the Mac;
  - the task runner, which spawns `claude -p` (Opus) per task, with the iglove MCP tools.
- **Main tools:**
  - screenshot (returns the image plus OCR lines), tap, tap_text, swipe, scroll, type_text, press_key, go_home, go_back;
  - spotlight, open_app, settings_page, phone_info (an iOS Shortcut shows the values on screen and OCR reads them);
  - do_steps (a batch of actions), run_task, task_status, approvals.
- **Route replay:** a successful task is compiled to a label-based route. Re-running the same goal replays it without the model and re-reads the answer values from the final screen.

## Measured
- **Benchmark:** six read-only tasks: Wi-Fi name, iOS version, storage, calculator by tapping keys, Safari example.com heading, Battery Health maximum capacity.
  - Baseline: 362 s total, 60 s per task.
  - Best first runs: 137 s.
  - Best repeat runs (route replay): about 47 s; a replay of a single Spotlight jump takes 2.3-2.8 s.
  - The latest code is safer but slower: Spotlight now goes Home and verifies before typing, and settings_page takes 4-18 s.
- **Model:** a trivial `claude -p` call takes about 2.8 s whether Opus or Haiku. A warm process saves only 0.35 s. A task is 3-17 model turns, each 1.5-2.5 s.
- **Phone:** after an input, the first visible change on the mirror arrives after about 0.28 s, and a page transition ends after about 1.1-1.2 s (Reduce Motion and Cross-Fade are already on).
  - Settle detection runs on the stick: 1/8-scale JPEG decode to a 24x52 thumbnail, flicker under 10 cells ignored, the screen counts as still after 350 ms.
  - One action is one HTTP round trip to the stick: commands, settle, frame and thumbnail.
- **Spotlight:**
  - Its top hit for "Wi-Fi" is a third-party app.
  - Settings resumes on the last page it showed.
  - cmd+space toggles Spotlight, and sometimes does nothing inside an app.
- **Shortcuts that POST data** ask permission on every run (Always Allow isn't kept). Showing the values on screen works unattended.
- **Model and keys:** the user runs Claude through `claude -p` and their subscription; API keys aren't wanted.

## The question
Think at a high level. **Which assumptions in this design, if changed, would make iPhone tasks much faster** (aim: 10-100x), for first runs and repeat runs alike?

For each idea give:
- the assumption it breaks;
- the mechanism;
- the expected speed-up, with reasoning from the numbers above;
- cost and effort;
- risks, including safety for a personal phone (it must never act without approval on risky steps);
- what to measure first.

Rank them. Include bold ideas, for example:
- a companion iOS app: iOS 27 can record its own screen, it has an on-device model, and it can use App Intents;
- other capture paths;
- skipping the UI entirely: Shortcuts, App Intents, URL schemes;
- speculative or pipelined actions;
- a different hardware link;
- running the model differently;
- caching or precomputing.

Say what you would NOT do and why. Max 900 words.

## Constraints for you
- **Read-only.** Read the repo freely.
- **Leave the phone alone.** Don't run iglove commands, don't touch the phone, the stick (ssh openstick-wifi) or the daemon, and don't edit files.
- **Web research is fine.** Keep the user's personal details out of searches.

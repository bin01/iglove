# iglove performance (2026-11-29)

The benchmark is six read-only tasks on a real iPhone 17 Pro (iOS 27.2.1), each run through `iglove do`, the way
an agent uses it. Every task starts from the Home Screen. The answers are checked automatically
(`mac/iglove/bench/`).

| Task | Baseline | First run now | Repeat run (route replay) | Speed-up |
|---|---|---|---|---|
| Battery Maximum Capacity | 95.9 s | 12.2 s | 2.3-2.7 s | 42x |
| iOS version | 56.7 s | 13.1 s | 2.6-3.0 s | 22x |
| Storage used/available | 28.8 s | 13.5 s | 2.7-3.9 s | 11x |
| Calculator 1234 x 5678 (by tapping keys) | 60.3 s | 31.4 s | 5.9 s | 10x |
| Wi-Fi network name | 58.5 s | 43.5 s | 6.9 s | 8.5x |
| Safari example.com heading | 62.2 s | 22.9 s | no route (the model runs) | 2.4x |
| **Total** | **362 s** | **137 s (2.7x)** | **46.5 s** | **7.8x** |

All replays in the final rounds were correct: 12/12 and 2/2.

## What changed, and where the time went

1. **One request per action.** Before, an action cost about 10 network round trips: each command, about 80 ms status polls while waiting for the screen to settle, a status check and the frame. Now `POST /act` on the stick runs the commands, waits there until the picture is still, and returns the frame, status and a 24x52 thumbnail in one reply. A tap went from 1.3-1.5 s to about 0.6-1.0 s.
2. **Settle on what the picture looks like, not its bytes.** Mirroring sends a rough frame and then sharper ones for 1-2 s, so the content kept "changing" and every action ran into the 4 s limit. The stick now compares 1/8-scale grayscale thumbnails (8 ms per frame) and treats sharpening flicker under 10 cells as still.
3. **Smaller frames, fetched only when needed.** Frames are scaled on the stick to 589x1280 (about 56 KB instead of 100-200 KB), at 10 fps. Replay steps and `screenshot=False` calls fetch no frame at all.
4. **Fewer model turns.** `spotlight` jumps straight to Settings pages, apps and web addresses. `tap_text` taps by label, using Vision text recognition (about 10 ms fast, 60-90 ms accurate). `screen_text` reads without an image. The task prompt asks for the shortest path.
5. **Route replay for repeats.** A successful run compiles into a route. Taps become labels, detours are dropped, keypad taps are batched into one request, and the answer values are re-read from the final screen by label, text pattern and position. A replay runs without the model, checks the final screen against the recorded one, and falls back to a normal run on any mismatch. That fallback caught every route that no longer fitted, without giving a wrong answer.

## Why not 100x

- **Model runs:** `claude -p` takes 3.4 s (low effort) to 4.6 s (medium) to start, before any phone work, and each model turn adds about 1-2 s. A first run can't go below about 8-10 s.
- **The phone itself:** after a key press, the first visible change arrives about 0.28 s later (HID, iOS, video encode, Wi-Fi, decode), and a page transition takes until about 1.2 s. A replay of one Spotlight jump plus reading the answer is about 2.3 s end to end. The floor is about 1.5 s per task, which caps a 60 s task at about 40x.
- **To go further:**
  - keep a warm Claude session, to save the 3-4 s start-up on first runs;
  - give the stick a better Wi-Fi link (it's 2.4 GHz only, with frequent beacon loss where the phone sits);
  - reuse answers without touching the phone, which no longer does the task.

## Shortcuts as a fast path (2026-11-29)
- **Sending to the network asks every time.** A shortcut that POSTs data (battery, Wi-Fi, iOS version) to the stick works, but iOS asks "Allow … to send N items to <stick-ip>?" on every run started from Spotlight or the play button. "Always Allow" isn't kept, with or without the Wi-Fi name, even with every Shortcuts Advanced option on. A person has to answer, so this route can't run unattended.
- **Showing on screen works unattended.** "iglove-show" displays `IGLOVE battery=.. wifi=.. ios=.. model=.. END` with Show Result, and iglove reads it with text recognition. No prompt appears, Wi-Fi name included.
  - `phone_info` (MCP), `iglove info` (CLI): 2.1-2.9 s, unattended.
  - Spotlight indexes a new shortcut after a short delay, so the very first run can miss.
- **Build and install:** `uv run python shortcuts/build_show.py` signs the file. Copy it to iCloud Drive, open it in Files on the phone, tap Add Shortcut, then delete the file.

## Reliability findings (2026-11-29, evening)
- **Low Power Mode** forces Auto-Lock to 30 s. keep-awake now checks every 5 s and nudges after 15 s idle.
- **Stick Wi-Fi:** bulk transfers stall when the stick is locked to a far mesh node. Lock it to the strongest node where the phone is (`pin-bssid.sh` on the stick, which undoes itself if the router is unreachable). Measured: 2 of 3 stalls on the far node, 4/4 fine on the near one.
- **Stuck drags:** taps worked but drags (swipes, scrolling, the Home swipe) silently did nothing for about 2 hours. Turning AssistiveTouch off and on fixed it.
- **The pointer can't have 8 buttons:** declaring 8 buttons in the absolute-mouse report made iOS ignore the pointer entirely. Reverted to 3. Extra buttons would need their own report.
- **phone_info result card:** Escape doesn't dismiss it, and while it shows, cmd+space does nothing. iglove swipes it away and checks it's gone.
- **tap_text safety:** a substring match let "Settings" hit "Reset Network Settings" in a search list. Nothing was reset (resets need the passcode, which iglove never enters), but taps now match only an exact label or a unique prefix.
- **Lock screen:** a task now stops at once with "unlock the phone" instead of spending model turns finding out.

## iPhone Mirroring backend (2026-11-29, night)

Same six tasks, driven through macOS iPhone Mirroring instead of the stick (`mac/iglove/iglove/mirror.py`).

| Round | Wi-Fi | iOS | Storage | Calculator | Safari | Battery | Total | Passed |
|---|---|---|---|---|---|---|---|---|
| Stick, best first run (v13) | 34 | 13 | 16 | 48 | 45 | 11 | 167 s | 6/6 |
| Mirroring, first run (v14m) | 150 | 20 | 24 | 54 | 60 | 11 | 318 s | 6/6 |
| Mirroring, repeat (v14m) | 149 | 13 | 23 | 14 | 50 | 5 | 254 s | 6/6 |

- More reliable: 12/12, with none of the stick's Wi-Fi stalls, stuck AssistiveTouch drags or lock-screen runs. Window captures take about 0.06 s. Home Screen and Spotlight are menu items (View › Home Screen, View › Spotlight) that work without taking focus.
- Slower: of 570 s over the 12 tasks, 345 s was the translation layer (a new `cua-driver` process per call, then capture polling to judge settle), 165 s model, 36 s OCR and frames. The Wi-Fi task took 149 s both times because of the Wi-Fi page route, not the backend.
- Taps, keys and typing are ignored unless delivered in the foreground, so each one brings the window forward and moves the Mac's pointer.

Decision: the stick stays the preferred backend. `backend auto` (the default) falls back to iPhone Mirroring when the stick isn't ready. Likely wins if mirroring matters more: one persistent `cua-driver` connection instead of a process per call, the stick's shorter settle rule, and fixing the Wi-Fi route.

Auto backend on the stick afterwards (v16-auto-stick): 6/6 in 292 s (wifi 147, ios 15, storage 17, calculator 50, safari 51, battery 12). Two stick bugs fixed on the way:
- The phone_info result card was dismissed with a fast flick, which does nothing on that card; it stayed up and blocked every later Spotlight. It's now swiped at normal speed.
- Spotlight pressed Return 0.3 s after typing, sometimes before any results, and settings_page then mistook the query in Spotlight's own field for the page title. Spotlight now waits for a matching result row, and the title only counts once the keyboard is gone.

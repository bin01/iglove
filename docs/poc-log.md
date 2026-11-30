# Plan: OpenStick as the iPhone agent's hands and eyes (POC)

Status: **approved 2026-11-29, in implementation.** Background: [research.md](research.md).

Decisions from review:
- Installing packages on the stick and swapping its USB gadget while testing: yes.
- iPhone is USB-C.
- AirPlay receiver visible on "HomeNet" with a PIN: yes.
- **Bluetooth first.** Order is now Phase 0 → Phase 4 (Bluetooth hands) → Phase 2 (eyes) → Phase 3 (Mac brain) →
  Phase 1 (USB hands, as the fallback and second mode). Phase numbers below are kept as written.

## Goal

Show that the OpenStick (`openstick-wifi`, UZ801 v3.0) can do the ESP32 board's job:

1. **Hands (USB):** act as a USB mouse + keyboard plugged into the iPhone.
2. **Hands (Bluetooth):** act as a Bluetooth LE mouse + keyboard with no cable into the phone.
3. **Eyes:** receive the iPhone's Screen Mirroring and serve the latest frame as a JPEG.
4. **Brain on the Mac:** a Python loop sends screenshots to Claude (Opus 5.5, computer use toolset) and turns its
   actions into taps, swipes and typing on the phone.

Done means: Claude completes a short task on the real iPhone ("Open Settings and go to Wi-Fi") in both USB and
Bluetooth mode, and we have numbers for frame delay, tap accuracy, CPU and RAM on the stick.

Not in scope: running the stock Manina iOS app against the stick (ESP32 protocol emulation), a hotspot, LTE,
audio, and the agent loop on the stick. Listed under "Later" at the end.

## Architecture

```
Mac  ── agent.py (Claude computer toolset) ──HTTP :7310 over "HomeNet"──▶  OpenStick: iad (Python daemon)
                                                                              ├─ POST /cmd  → HID backend
                                                                              │     usb: /dev/hidg0 (configfs gadget "ia")
                                                                              │     ble: BlueZ HID-over-GATT peripheral
                                                                              └─ GET  /snap → latest JPEG
                                                                                    ▲
iPhone ──Screen Mirroring over "HomeNet"──▶ uxplay (headless, "OpenStick Agent") ─┘ (writes /run/ia/frame.jpg)
   ▲
   └── AssistiveTouch pointer ◀── USB HID (cable + USB-C OTG adapter) or Bluetooth LE HID
```

Why this shape:
- The stick keeps the firmware's text command lines (`abs X Y`, `click`, `type TEXT`, `key cmd+space`, ...) as its
  API, so the semantics, timings and lessons in `hid_bridge.ino` carry over one to one, and a later ESP32-protocol
  shim can reuse the same code.
- The Mac does all model work. The stick does only HID, video and a tiny HTTP server, which keeps RAM low.
- Everything is on the home network, so no hotspot work is needed now.

## Project layout (in this folder)

```
stick/
  gadget/ia-gadget.sh          up | down | status. "up" removes the "dual" gadget and creates the HID-only "ia" gadget; "down" restores "dual"
  iad/                         Python package (uv project), runs on the stick
    pyproject.toml
    iad/__main__.py            CLI: iad serve --backend usb|ble --pointer abs|rel
    iad/reports.py             HID report descriptors and report encoders (copied from the firmware, with credit)
    iad/commands.py            the firmware line protocol: parse + run, with the firmware's timings
    iad/backend_usb.py         writes reports to /dev/hidg0
    iad/backend_ble.py         BlueZ D-Bus GATT app: HID service, advertisement, Just Works agent
    iad/video.py               supervises uxplay, serves the newest frame
    iad/http.py                POST /cmd, GET /snap, GET /status (stdlib http.server, no framework)
    tests/                     unit tests with a fake HID sink
  systemd/iad.service, ia-uxplay.service   (installed but NOT enabled at boot)
  deploy.sh                    rsync stick/ to the stick, uv sync there
mac/
  agent/                       uv project
    pyproject.toml             anthropic, pillow, httpx
    agent/stick.py             HTTP client for iad
    agent/actions.py           computer toolset action → command lines (pure, unit tested)
    agent/loop.py              the Claude loop
    agent/__main__.py          `uv run -m agent "Open Settings and go to Wi-Fi"`, plus `tap X Y`, `snap` helpers for manual tests
  tests/
README.md                      how to run it, and the required credit line for esp32-iphone-agent
```

## Phase 0: prepare the stick (changes the stick; needs your OK)

1. `sudo apt install python3 python3-venv bluez uxplay gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-libav`
   (~150-250 MB on disk of the 1.8 GB free). Install `uv` for the `user` account (its standalone aarch64 build).
2. Leave the stick's other services running. If RAM runs out during tests I will tell you before stopping anything.
3. Nothing is enabled at boot. A reboot always returns the stick to today's state (the `dual` gadget, no `iad`,
   no `uxplay`).

## Phase 1: USB hands

**Gadget (`ia-gadget.sh up`).** Unbind and remove `dual` (`gt rm -rf dual`), `modprobe usb_f_hid`, then create
`/sys/kernel/config/usb_gadget/ia` with one `hid.usb0` function (protocol 0, subclass 0, report_length 9) whose report
descriptor combines, with report IDs as the ESP32 Arduino core does in one HID interface:

| Report ID | Device | Source |
|---|---|---|
| 1 | keyboard (modifiers + 6 keys) | Arduino `USBHIDKeyboard` |
| 3 | consumer control (16-bit usage: AC Home `0x0223`, Eject `0x00B8`) | Arduino `USBHIDConsumerControl` |
| 10 | absolute mouse: 3 buttons, X/Y 0..32767, wheel | `abs_mouse.h`, byte for byte |
| 2 | relative mouse (only with `--pointer rel`) | Arduino `USBHIDMouse` |

Absolute is the default (`--pointer abs`). The firmware's `--abs` build shows that iOS with AssistiveTouch maps X/Y
straight to screen fractions, so there is no homing or calibration. `bMaxPower` = 100 mA to start (some iOS hosts
refuse a device that asks for more), `bcdUSB` 0x0200, our own VID/PID and strings. `down` restores `dual` with
`gt load dual.scheme dual`.

**Commands (`commands.py`).** Same lines and replies as `hid_bridge.ino run()`: `ping`, `reset`, `abs X Y [STEP]`,
`move DX DY [S]`, `home`, `press`, `press_for MS`, `release`, `click`, `flick DX DY [S]`, `scroll A B`, `type TEXT`,
`key COMBO`, `homescreen`. Timings copied from the firmware:

```python
STEP_MS = 0.008        # report interval while moving or gliding
ABS_SETTLE = 0.060     # iOS ignores X/Y in a report that changes a button: move, wait, then press
ABS_STEP = 245         # per report while dragging with the button held (a jump would be a flick)
CLICK_HOLD = 0.060
```

`abs` with the button up = one move report + 60 ms settle. With the button held = glide in `ABS_STEP` steps every
8 ms (the firmware's `glideTo`), so a drag scrolls a list as far as it is dragged. `type` maps ASCII to keyboard usages
(US layout, with shift) one key at a time. `press_for` uses a timer so a lost `release` never leaves the button down.
If `/dev/hidg0` blocks (phone locked, USB suspended) we time out after 1 s and reply `err phone usb asleep (unlock the
phone)`, as the firmware does.

**HTTP (`http.py`).** `POST /cmd` with one line in the body returns `ok …` / `err …`. `GET /status` returns backend,
pointer mode, UDC state, uxplay state and frame age. Listens on the home network only. No auth for the POC (it is
your LAN); a shared token header is an easy add if you want one.

**Test on the phone (needs you).** Plug the stick into the iPhone (USB-A → USB-C OTG adapter; Lightning needs the
*powered* camera adapter). Turn on AssistiveTouch. Check that the UDC goes to `configured`. From the Mac, run
`uv run -m agent tap 0.5 0.5`, a drag, typing in Notes, `key cmd+space`, `homescreen`. Watch for "accessory uses too
much power". If the stick browns out on phone power, retry with the modem off (`qcom_q6v5_mss` stopped).

## Phase 2: eyes (UxPlay)

`ia-uxplay.service` runs, roughly:

```
uxplay -n "OpenStick Agent" -nh -fps 5 -s 720x1560 -as 0 -avdec \
       -vs "videorate ! video/x-raw,framerate=2/1 ! jpegenc quality=80 ! multifilesink location=/run/ia/frame.jpg"
```

Options to verify on the stick, in this order (keep the first one that works):

1. **`-vs` with a sink chain** as above. UxPlay builds its pipeline from text, so a chain may be accepted. Decoding
   with `avdec_h264` (software). Simplest.
2. **`-vrtp`** to forward the decrypted H.264 over RTP to a local `gst-launch-1.0` pipeline that decodes and writes the JPEG.
3. **Hardware decode** (`-v4l2`, Venus) if software decoding uses too much CPU. Needs a `/dev/video*` node, which is
   missing now, so this is a stretch.

`-fps 5` and the 720x1560 size match what the ESP32 advertises, which keeps the stream small. Screen Mirroring only
sends frames when the screen changes, so the newest JPEG is the current screen. `/snap` returns it with its age.
`-as 0` turns audio off. To keep other devices on the home network from mirroring to it, use UxPlay's PIN option
(`-pin`) or its client allow-list.

**Measure:** time from a tap until the frame shows the change, CPU and RSS of uxplay while the screen animates, and
whether frames keep coming after 10 minutes.

## Phase 3: brain on the Mac

Messages API with the **computer toolset** (`{"type": "computer_toolset_20260801"}`, GA, no beta header; required
for Opus 5.5) and model `claude-opus-5-5` with adaptive thinking and effort `medium` (raise to `high` if it struggles).
The SDK's Tool Runner doesn't fit an Anthropic-defined toolset, so this is a manual loop:

```python
while True:
    resp = client.messages.create(model="claude-opus-5-5", max_tokens=16000,
        thinking={"type": "adaptive"}, output_config={"effort": "medium"},
        system=SYSTEM, tools=[{"type": "computer_toolset_20260801",
                               "configs": {"zoom": {"enabled": False}}}, GO_HOME_TOOL],
        messages=messages)
    if resp.stop_reason == "refusal": stop and report
    messages.append({"role": "assistant", "content": resp.content})
    if resp.stop_reason != "tool_use": break
    results = [run(block) for block in resp.content if block.type == "tool_use"]   # all in one user message
    messages.append({"role": "user", "content": results})      # each result echoes "toolset_name": "computer"
```

Action mapping (`actions.py`, unit tested). Screenshots go to Claude at their own size (scaled down to fit the image
limits if needed), so Claude's coordinates are pixels of that image:

| Toolset member | Commands to the stick |
|---|---|
| `screenshot` | `GET /snap` → image result |
| `left_click(x, y)` | `abs X Y` (x/W·32767, y/H·32767), then `click` |
| `double_click`, `triple_click` | `abs`, then 2 or 3 × `click` with 80 ms between |
| `left_click_drag` / `left_mouse_down` + `mouse_move` + `left_mouse_up` | `abs` start, `press`, `abs` end (glides), `release` |
| `scroll(x, y, direction, amount)` | a drag at (x, y), since a swipe is how iOS scrolls (wheel as fallback) |
| `type(text)` | `type TEXT` in chunks of ≤ 64 bytes |
| `key("Return")`, `key("cmd+space")` | `key enter`, `key cmd+space` (name map in `actions.py`) |
| `wait` | sleep |
| custom `go_home` tool | `homescreen` (USB) or a fast swipe up from the home bar (Bluetooth) |

The system prompt tells Claude it is controlling an iPhone in portrait, that a click is a tap, how to scroll, to use
`go_home` instead of a Home key, and to stop and ask before payments, purchases or deletions. Per step it logs the
screenshot and action to `runs/<time>/` so a run can be replayed. API errors (5xx, quota, refusal) stop the run and say
why. They are never retried in a loop (the upstream AGENTS.md rule, which is a good one).

Credentials: the default `anthropic.Anthropic()` client (ANTHROPIC_API_KEY or an `ant auth login` profile). I will
check `ant auth status` before asking you for anything.

## Phase 4: Bluetooth hands

`backend_ble.py` registers, over BlueZ's D-Bus API (`dbus-fast`):

- **HID service 0x1812:** Report Map (0x2A4B, the same descriptor as USB), HID Information (0x2A4A), HID Control Point
  (0x2A4C), Protocol Mode (0x2A4E), one Report characteristic (0x2A4D, notify) per input report with a Report Reference
  descriptor (0x2908), and a keyboard output report for LEDs. Characteristics need encryption (`encrypt-read`), so
  iOS pairs.
- **Battery (0x180F)** and **Device Information (0x180A, PnP ID)**, which iOS expects from a HID device.
- **Advertisement:** name "OpenStick Agent", appearance 0x03C2 (mouse), service 0x1812.
- **Agent:** `NoInputNoOutput` (Just Works), like the ESP32 (LE Secure Connections, bonding).
- `bluetoothd` started with `--noplugin=input` if BlueZ's own HID plugin gets in the way.

Pair from **Settings › Accessibility › Touch › AssistiveTouch › Devices › Bluetooth Devices** (as in
`docs/bluetooth-hid.md`). Over Bluetooth the stick is powered by its charger, not by the phone.

Two unknowns, tested in this order:
1. **Absolute pointer over Bluetooth.** The ESP32 only uses relative over BLE, so nobody has checked whether iOS
   takes an absolute report there. Try it first, since it removes calibration.
2. **Relative fallback.** `home` slams the pointer into the top-left corner (the firmware's sequence), then moves in
   equal-size reports (`pace.c`: iOS accelerates by report speed, so constant-speed reports keep the gain linear).
   A one-time calibration moves a known distance and finds the pointer in two screenshots to get pixels per unit.
   `left_click` then becomes `home` + paced `move` + `click`.

If BlueZ's HID-over-GATT does not pair or deliver input on iOS, the fallback is classic Bluetooth HID (L2CAP PSM
0x11/0x13 + an SDP record), which iOS also accepts for AssistiveTouch.

Home over Bluetooth: iOS ignores AC Home (firmware note), so `go_home` sends a fast swipe up from the bottom edge
(`flick`).

## Testing

- **Mac unit tests (`uv run pytest`):** report encoding checked byte for byte against the firmware's descriptors and
  report layouts; the command parser and timings with a fake HID sink (records reports and gaps); computer-toolset
  action → command mapping including scaling and edge clamping; keyboard map for every printable ASCII character.
- **On the stick, no phone:** `ia-gadget.sh up/status/down` round trip; `iad` with `--backend usb` writes to
  `/dev/hidg0`; BlueZ advertisement shows up in a scan from the Mac; uxplay is visible over mDNS from the Mac
  (`dns-sd -B _airplay._tcp`).
- **With the phone (you plug in, enable AssistiveTouch, pair and start mirroring; I drive it):** the Phase 1, 2 and 4
  checks, then the agent task in both modes.
- **Linters:** `ruff` and `pyright` on both packages.

## Risks and fallbacks

| Risk | Sign | Fallback |
|---|---|---|
| iPhone cannot power the stick | "accessory uses too much power", resets | modem off; powered USB-C hub between the two; or Bluetooth mode only |
| HID gadget enumerates but iOS ignores the absolute report | pointer does not move | `--pointer rel` with homing + calibration (as in Bluetooth) |
| UxPlay too heavy for ~200 MB / 1 GHz | OOM, frames lag seconds | lower `-s`/`-fps`; hardware decode; snapshot only on request (decode one GOP per `/snap`); stop other services during runs (only with the owner's OK) |
| iOS 18/26 mirroring incompatible with UxPlay 1.71 | phone cannot connect | build current UxPlay from source on the stick |
| BLE HID unreliable on WCN3620 | pairing fails, input lags | classic BT HID; else Bluetooth stays a known limit of this stick |
| Losing SSH to the stick | Wi-Fi drops | nothing starts at boot, so unplug and replug it; the default `dual` gadget and Wi-Fi come back |

## Alternatives considered

- **Go instead of Python on the stick:** one static binary and about a third of the RAM, but BlueZ D-Bus GATT work is
  quicker to iterate in Python. Switch if RAM is the bottleneck.
- **Run the stock Manina iOS app against the stick** (emulate the ESP32 BLE service and its TCP 7201 video framing):
  gives you their polished app, but it is the largest piece of work and depends on the BLE side working first.
  A good "Phase 5" once Phases 1-4 work.
- **Hotspot instead of the home network:** needed only away from home. hostapd is already installed. Later.
- **Agent loop on the stick over LTE:** fully standalone. Later, after the Mac loop works.

## Licensing

The descriptors and timings come from esp32-iphone-agent (MIT, Henry Yuan). The README will keep its copyright
notice and the credit line its AGENTS.md asks for. UxPlay is GPL-3 and runs as a separate program; none of its code
is copied in.

## Questions for you

1. OK to install the Phase 0 packages on the stick and to swap its USB gadget while testing (reboot restores it)?
2. Is your iPhone USB-C or Lightning? And do you have a USB-A (female) → USB-C (male) OTG adapter?
3. OK to leave the AirPlay receiver visible on "HomeNet" while testing, with a PIN?
4. Order: I proposed USB first, then eyes, then the Mac loop, then Bluetooth. Do you want Bluetooth earlier?

Answered in review: 1 yes, 2 USB-C, 3 yes, 4 Bluetooth first.

## Changes during implementation (2026-11-29)

- **Bluetooth is not possible on this stick.** The board is a UZ801 v3.0. Root cause investigated in research.md
  ("Bluetooth root cause investigation"): the radio never transmits or receives with stock or DragonBoard firmware,
  Wi-Fi on or off; most likely the board does not wire the WCN3620 Bluetooth interface (not the antenna, which is shared). Measured: every HCI command succeeds and the stick advertises, but in 10 s of
  active LE scanning it received **zero** advertising reports, also with Wi-Fi disconnected (no coexistence effect).
  The BlueZ HID-over-GATT backend is built and kept (`iad/backend_ble.py`) for a stick revision with an antenna.
  USB is now the main path.
- **Brain uses `claude -p`, not the API.** You declined an API key and asked for `claude -p`. The Mac side is now an
  MCP server (`mac/agent/agent/mcp_server.py`: screenshot, tap, double_tap, long_press, swipe, scroll, type_text,
  press_key, go_home, wait). `uv run -m agent run "TASK"` starts `claude -p --model opus` with only that server allowed.
  The Messages API loop was removed.
- `iad.service` defaults to USB: starting it brings up the HID gadget, stopping it restores OpenStick's `dual` gadget.
- Extra package: `gstreamer1.0-plugins-bad` (UxPlay needs `h264parse`). Disk free after install: 864 MB.

## Todo

### Phase 0: stick prep
- [x] apt install python3, python3-venv, bluez, uxplay, GStreamer base/good/bad/libav/tools
- [x] install uv for `user`
- [x] record RAM/disk after install (195 MB RAM available, 864 MB disk free)

### Phase 4 (first): Bluetooth hands
- [x] `iad/reports.py`: report map (mouse id 1, keyboard id 2, consumer id 3 as in the firmware's BLE build; abs mouse id 4)
- [x] `iad/commands.py`: firmware line protocol over a `Sink` interface, with the firmware's timings
- [x] `iad/backend_ble.py`: BlueZ GATT app (HID, Battery, Device Info), advertisement, Just Works agent
- [x] `iad/http.py` + `iad/__main__.py`: `POST /cmd`, `GET /status`, `GET /snap`
- [x] unit tests: report bytes, command parsing and timing with a fake sink
- [x] `stick/deploy.sh` and `systemd/iad.service` (not enabled at boot)
- [x] on the stick: bluetoothd running, advertisement registered (HCI trace OK)
- [ ] ~~with the phone: pair~~ blocked: no Bluetooth antenna on UZ801 v3.0 (see above)
- [ ] ~~relative fallback over Bluetooth~~ blocked (same)
- [x] Bluetooth `go_home` via flick from the home bar (mapped, untested)

### Phase 2: eyes
- [x] uxplay headless with PIN 7310, JPEG sink via `-vs` chain; advertised on "HomeNet" as "OpenStick Agent"
- [x] `/snap` serves the newest complete frame + age (unit tested)
- [x] `systemd/ia-uxplay.service` (not enabled at boot)
- [ ] with the phone: mirror, check frames arrive; measure delay, CPU, RSS

### Phase 3: brain on the Mac
- [x] `mac/agent/agent/stick.py` HTTP client
- [x] `mac/agent/agent/actions.py` action → commands, with scaling; unit tests
- [x] `mac/agent/agent/mcp_server.py` for `claude -p` (replaces the API loop)
- [x] `mac/agent/agent/__main__.py`: `run TASK`, `tap FX FY`, `snap`, `cmd LINE`, `status`
- [x] smoke test: `claude -p` finds the server, calls `screenshot`, reports "no frame: start Screen Mirroring"
- [ ] end-to-end: "Open Settings and go to Wi-Fi" (needs the phone)

### Phase 1 (last → now main): USB hands
- [x] `stick/gadget/ia-gadget.sh` up/down/status (cycle tested; `dual` restored)
- [x] `iad/backend_usb.py` (/dev/hidg0, timeout when suspended)
- [ ] with the phone: plug in (USB-A → USB-C OTG adapter), tap/drag/type/home, power check
- [ ] end-to-end task over USB

### Wrap-up
- [x] README with run steps and credit line
- [x] ruff + pyright clean, tests green (stick 108, Mac 8)
- [ ] results (numbers, what worked, what didn't) written back into this file

### USB HID check on a Mac host (2026-11-29)
- The stick was plugged into the Mac, with `iad` running. macOS enumerated it as "iPhone Agent HID" (VID 0x1209, PID 0x5151, mouse usage) and the UDC state read `configured`; `/status` said `ready: ok`.
- Sent `abs 16384 16384` once. The Mac cursor went from (556,225) to (864,558), the exact centre of the 1728x1117 screen. So the absolute pointer report works on a real host.
- `iad` and `ia-uxplay` now start at boot. `iad` is ordered after `usb-gadget.service` so that it takes the USB port from the stock gadget.

### End-to-end on the iPhone over USB (2026-11-29)
- **Setup:** the iPhone (USB-C) powers the stick through a USB-C to USB-A adapter. The stick boots, and `iad` and `ia-uxplay` start on their own. iOS accepts the HID gadget (UDC `configured`), and with AssistiveTouch on the pointer appears.
- **Mirroring:** works to "OpenStick Agent" (PIN 7310). Frame age when a screenshot was taken was 51–414 ms over 8 shots. UxPlay writes frames only when the screen changes, so the age grows on a static screen.
- **Pointer:** `abs 16384 16384` lands at the exact centre (359,779 of 718x1560). Clicks work: one tap closed the Screen Mirroring menu, a second closed Control Center.
- **Home key does not work here:** `homescreen` (consumer AC Home) did nothing while Control Center was open. Not yet tested from inside an app. The agent got around it with taps and search.
- **Task:** `uv run -m agent run "Open Settings and go to Wi-Fi"` succeeded, with 25 turns in 30 s (claude -p reported $0.34). Settings reopened on an old search and subpage; the agent backed out, opened Wi-Fi, and confirmed "HomeNet" connected. The final screenshot was checked by hand.
- **Stick load during and after the run:**
  - uxplay: 66 MB RSS, average CPU about 8%, peaks near 40%.
  - iad: 21 MB RSS.
  - 146 MB of RAM still available.
  - Power from the iPhone was stable for the whole session.

### Wi-Fi: stick pinned to one mesh node (2026-11-29)
- **Symptom:** from 16:28 the stick roamed between three mesh nodes every 1-5 minutes. Small pings stayed fine, but bulk transfers from the stick fell to about 8 KB/s. A 100 KB screenshot took 13 s or timed out, and 1 MB over SSH didn't finish in 2 minutes. Signal was 65-67%, and power save was already off.
- **Fix:** `nmcli connection modify HomeNet 802-11-wireless.bssid <nearest-node-bssid>`. It was applied by `/home/user/pin-bssid.sh` on the stick, which undoes the pin by itself if the router is unreachable for 2 minutes.
- **After the fix:** a screenshot takes 0.17-0.55 s, and 1 MB takes 1.5 s.
- **To undo:** `nmcli connection modify HomeNet 802-11-wireless.bssid ""`.
- **If the phone and stick move to another room,** pin the nearest node instead (`nmcli -f BSSID,SIGNAL dev wifi`).

### iglove on the real phone (2026-11-29, iOS 26)
- **Home:** the USB consumer Home key (AC Home) and cmd+h do nothing, both in apps and in Control Center. A fast swipe up from the bottom edge works, so `go_home` swipes, and tries twice in case the first swipe only closes a sheet or Control Center.
- **Spotlight:** cmd+space opens it ("Search or Ask"), but a swipe down on the Home Screen does not. `open_app` does Home, then cmd+space, the name, and Return. Verified: it opened Settings.
- **Back:** a slow drag from the left edge works most of the time (worked 2 of 3 tries), and a fast flick never does. `go_back` tries twice, then tells the agent to tap the app's Back button.
- **Did an action change the screen?** New frames can't tell us, because the AssistiveTouch pointer redraws (it moves and fades). Instead, compare 24x52 grayscale thumbnails before and after, ignoring the cells around the pointer, and count a change when at least 2 cells differ by more than 20. Measured: no-ops change 0-2 cells, all under the pointer; real changes alter 27-1206 cells. Actions that change nothing now say "the screen did not change".
- **Auto-Lock:** on this phone it tops out at 5 minutes, and the options are greyed out (likely a management profile). There's no "Never".
- **keep-awake:** opt-in (`iglove keep-awake on`). It nudges the pointer after 60 s of no activity, and never nudges a locked or unplugged phone.
- **MCP bug fixed:** tools typed as `list[Any]` made the MCP library try structured output, which failed on images. They now use `structured_output=False`, and a test calls the tools through the MCP layer.
- **End to end:** a fresh `claude -p` session used the iglove MCP tools to run "In Settings, turn off Raise to Wake". The task asked "Turn off Raise to Wake?", the session denied it, the task ended `done` with nothing changed (49 s), and Raise to Wake was verified still on.
- **keep-awake verified:** with it on and the phone untouched from about 17:08:50 to 17:15:46 (about 7 minutes, past the 5-minute Auto-Lock), the phone stayed unlocked. USB stayed `configured`, and a new frame arrived every minute from the nudges. Without it, the phone locked after 5 minutes (16:09 to 16:14).
- **Battery:** the phone powers the stick and keeps its screen on. The battery fell from 34% (16:08) to 23% (17:15), about 10% an hour. To run docked for long, use a USB-C hub with power pass-through, so the phone charges while it powers the stick.

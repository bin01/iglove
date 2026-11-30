# Research: can an OpenStick replace the ESP32 board in esp32-iphone-agent?

Date: 2026-11-29. Upstream revision read: `onehumanbeing/esp32-iphone-agent@ffcdba4` (2026-11-28).
Clone used for reading: a temporary clone.

## Your stick (surveyed read-only over SSH, 2026-11-29)

Reached as `openstick-wifi` (<stick-ip>, from `~/.ssh/config`). SSH only works outside the sandbox.

| | Found |
|---|---|
| Board | `uz801 v3.0 4G Modem Stick` (device tree model) |
| OS / kernel | Debian 13 (trixie), `6.6.0-msm8916` |
| RAM | 317 MB usable, ~200 MB available, no swap. two other user services (~100 MB together) are running |
| Disk | 3.4 GB root, 1.8 GB free |
| CPU | 4 cores, 998 MHz max |
| Wi-Fi | `wlan0` in station mode on your home Wi-Fi "HomeNet" (NetworkManager). AP mode supported, 2.4 GHz only |
| USB gadget | configfs gadget `dual` (CDC-ECM + RNDIS) loaded by `usb-gadget.service` via `gt load dual.scheme`; UDC `ci_hdrc.0` state `powered` (on a charger, not enumerated) |
| HID gadget | `CONFIG_USB_CONFIGFS_F_HID=y`, `usb_f_hid.ko` present (not loaded) |
| Bluetooth | `hci0` present, rfkill unblocked, `btqcomsmd` loaded. BlueZ is **not installed** (candidate 5.82) |
| Video decode | `venus_dec` loaded, but no `/dev/video*` node yet |
| Packages | `python3` not installed (3.13.5 available), `uxplay` 1.71.1 available, `hostapd` installed, `avahi-daemon` running, `sudo` without password works |
| Kernel log | Two `cfg80211`/`mac80211` WARNINGs at 68 s from a Wi-Fi reconnect by NetworkManager. Not Bluetooth-related |

What this changes:
- No kernel work at all: HID gadget and Bluetooth drivers are already in this kernel.
- No hotspot needed for the POC: the phone, the stick and the Mac are all on "HomeNet", so AirPlay works over the home
  network (like the ESP32's LAN mode).
- RAM is the tight resource. UxPlay + GStreamer + a Python daemon must fit in ~200 MB next to the other services.
- Changing the USB gadget removes the stick's USB-network recovery path (192.168.5.1) while it is active. Access stays
  over Wi-Fi, and a reboot brings back the `dual` gadget as long as we do not make our gadget start at boot.

## Short answer

Yes, it looks feasible, and the OpenStick is in several ways a better fit than the ESP32. Each thing the ESP32 does
has a standard Linux equivalent, and the stock postmarketOS kernel that OpenStick images use already ships every
driver we need (checked, see "Kernel check"). No kernel rebuild is needed.

The hard part is not the stick. It is compatibility with the project's iOS app, which expects the ESP32's exact
Bluetooth LE GATT service and Wi-Fi protocols. A POC should first prove the three basic jobs (hands, eyes, brain)
on the stick with our own small driver, and only then decide whether to emulate the ESP32 protocol for the stock app.

Nothing has been tested on hardware yet. No OpenStick or iPhone is attached to this Mac (checked `system_profiler`).

## What the ESP32 board does today

From `README.md`, `docs/ble-protocol.md`, `docs/cli-protocol.md`, `docs/hid-mode-switch.md`, and
`hardware/hid_bridge/hid_bridge.ino`:

```
iPhone ──Screen Mirroring (Wi-Fi)──▶ ESP32-S3: AirPlay receiver ──Wi-Fi TCP :7201──▶ iOS app (same iPhone)
   ▲                                    own hotspot, H.264 passthrough               decode → vision model → action
   └──────── USB HID mouse + keyboard ◀──────────── BLE commands ◀───────────────────────┘
```

| Job | How the ESP32 does it | Code |
|---|---|---|
| Hands | USB HID composite: relative mouse, keyboard, consumer control (AC Home `0x0223`, Eject). Optional absolute mouse build (`--abs`, report id 10, X/Y 0..32767). Optional BLE HID mode. iOS turns mouse input into taps when AssistiveTouch is on. | `hid_bridge.ino` `run()`, `abs_mouse.h`, `hid_dual.cpp`, `ble_hid.cpp` |
| Eyes | Own Wi-Fi hotspot (2.4 GHz), mDNS, AirPlay mirroring receiver ported from UxPlay (FairPlay, pairing, RTSP, mirror stream decrypt). Keeps the H.264 GOP without decoding and forwards it over TCP 7201 (or UDP 7200, or BLE notify). Also forwards AirPlay audio (AAC-ELD). | `src/airplay/*` (GPL-3), `src/video/gop.c`, `video_link.cpp`, `wifi_video_tcp.cpp` |
| Command link | BLE GATT service `6e400001-a9e8-4b1b-9c39-6d6f8a3c0000`: `cmd`, `reply`, `status` (JSON every 1 s), `video`, `net` (encrypted read gives hotspot SSID, password and a per-boot video token). A second service `...0010` for the `esp32agent` CLI with app-layer X25519 + HKDF + AES-GCM, also on TCP 7202. | `ble_link.cpp`, `cli_link.cpp`, `cli_tcp.cpp`, `src/cli/cli_proto.c` |
| Brain | Not on the board. The iOS app (or the CLI/MCP server on a computer) runs the vision model loop. | `ios/`, `cli/` |

The command set the board accepts is a short text line protocol: `ping`, `reset`, `home [MS [UP]]`, `move DX DY [S]`,
`abs X Y [STEP]` (absolute builds), `press`, `press_for MS`, `release`, `click`, `flick DX DY [S]`, `scroll A B`,
`type TEXT`, `key COMBO` (`enter`, `cmd+space`, `eject`, ...), `homescreen`, plus `stream on|off`, `snap`, `res`,
`fps`, `net`, `own`, `hidmode` and others. Each of these maps directly to a few HID reports or a video buffer action.

## What an OpenStick is

OpenStick is a Debian (or postmarketOS) image for cheap Qualcomm MSM8916 4G USB dongles (UFI001B/UFI001C/UFI003,
UZ801 and similar).

| | OpenStick dongle | XIAO ESP32-S3 |
|---|---|---|
| CPU | 4x Cortex-A53, ~1.0-1.2 GHz | 2x Xtensa LX7, 240 MHz |
| RAM / storage | 512 MB / 4 GB eMMC | 8 MB PSRAM / 8 MB flash |
| OS | Debian 12 or postmarketOS, kernel 6.12 | ESP-IDF / Arduino |
| Wi-Fi | Qualcomm WCN3620, 2.4 GHz 802.11n, AP mode works (OpenStick's default image runs an AP, 192.168.4.1) | 2.4 GHz |
| Bluetooth | WCN3620 BT (driver `btqcomsmd`); BlueZ status on these sticks is mixed in user reports | BLE 5 |
| USB | ChipIdea controller, device (gadget) mode; OpenStick sets up an RNDIS gadget at boot | Native USB device |
| Extra | LTE modem with SIM slot, hardware H.264 decoder (Venus, V4L2) | none |
| Connector | USB-A plug | USB-C |
| Boot time | tens of seconds | under 1 s |
| Price | about $5-15 | about $7 |
| Setup | Flashing via EDL/fastboot, several PCB revisions, real brick risk; back up the modem/persist partitions first | Flash from a browser |

## Kernel check (done)

I downloaded `linux-postmarketos-qcom-msm8916-6.12.1-r2.apk` from the postmarketOS v25.06 mirror (the kernel
OpenStick-Builder uses) and listed its modules. Everything a POC needs is present:

| Need | Module in the stock kernel |
|---|---|
| USB gadget framework | `libcomposite.ko`, `udc-core` (builtin), `ci_hdrc_msm` (builtin) |
| USB HID gadget (mouse, keyboard, consumer) | `usb_f_hid.ko` → `/dev/hidgN` |
| USB networking to the phone (optional) | `usb_f_ncm.ko`, `usb_f_ecm.ko`, `usb_f_rndis.ko` |
| Wi-Fi | `wcn36xx.ko` |
| Bluetooth | `bluetooth` (builtin), `btqcomsmd.ko`, `hidp.ko`, `bnep.ko`, `uhid.ko` |
| Hardware H.264 decode (snapshots) | `venus-core.ko`, `venus-dec.ko` |

This removes the biggest unknown I expected (having to build a kernel with `CONFIG_USB_CONFIGFS_F_HID`).

## Mapping each job to the stick

### Hands: USB HID gadget (high confidence)

- A configfs gadget at `/sys/kernel/config/usb_gadget/` with three `hid.usbN` functions (or one function with
  report IDs) using the same descriptors as the firmware: relative mouse, absolute mouse (copy the bytes from
  `abs_mouse.h`), keyboard, consumer control. A small daemon writes reports to `/dev/hidg*`.
- The RNDIS/NCM function OpenStick uses for SSH has to be swapped out or kept alongside. When the stick is plugged
  into the iPhone, the iPhone is the host, so SSH over USB is lost anyway; use the stick's Wi-Fi AP for access.
- Use the absolute mouse. The upstream `--abs` build shows iOS with AssistiveTouch maps absolute X/Y straight to
  screen fractions, so the agent can tap a model's coordinates with no homing, calibration or pointer search
  (CHANGELOG entry for #99). One rule from `abs_mouse.h`: iOS ignores X/Y in a report that also changes a button,
  so move in one report, wait, then press.
- Home: consumer `AC Home` over USB works on iPhone (firmware `homescreen`).
- Gadget identity (VID/PID/strings) can be anything, so it is no more detectable than the ESP32
  (see `docs/input-probe.md` for what apps can see either way).

Physical: USB-C (male) to USB-A (female) OTG adapter into the iPhone. Lightning iPhones need the camera adapter,
and the plain one likely cannot power the stick; use the powered "Lightning to USB 3 Camera Adapter".

### Eyes: AirPlay receiver (medium-high confidence)

- The ESP32 receiver is itself a port of UxPlay. On the stick we can run UxPlay as is (Debian packages it; check
  the bookworm version) with avahi on the AP interface, headless, and take the H.264 stream without rendering it
  (UxPlay has video dump and RTP-forward options; which one fits best needs a test).
- Snapshot for the model: decode the latest IDR (+ following P-frames) to JPEG with ffmpeg in software or with
  Venus through V4L2. At the firmware's default 480x1040 advertised size (iPhone sends 718x1560) at 5 fps,
  a Cortex-A53 should cope, but this needs measuring.
- Wi-Fi: hostapd AP on `wlan0`, the phone joins it and picks the receiver in Screen Mirroring. Same as today.
- Note: AirPlay mirroring discovery is mDNS over Wi-Fi. It does not need Bluetooth on the receiver.

### Brain: where the agent loop runs (choice)

1. **On a Mac (fastest POC).** A Python script (or an MCP server for Claude Code) on the Mac reaches the stick
   over the stick's AP or LAN: `GET /snap` returns a JPEG, `POST /cmd` takes the firmware's command lines.
   Claude looks at the screenshot and sends `abs X Y`, `click`, `type`, ...
2. **On the stick itself.** It has Linux, 512 MB RAM and its own LTE modem, so it can call the Claude API directly.
   Then nothing but the phone and the stick is needed, and no iOS app either. This is something the ESP32 cannot do.
3. **The stock iOS app, unchanged.** The stick would have to emulate the ESP32: the BLE GATT service and its
   bonding behaviour, the `status` JSON, the `net` characteristic, TCP 7201 video framing with `hello <vtok>`,
   `ka`, `resync`, `at <ms>`, and so on. Doable with BlueZ's D-Bus GATT API, but it is the largest piece of work and
   depends on WCN3620 BLE peripheral mode working well, which user reports leave uncertain. Not for the first POC.

## Where the OpenStick is better

- The phone keeps internet while on the board's hotspot: the stick can share its LTE connection (NAT) to the AP.
  Today the phone uses cellular because the ESP32 hotspot takes its Wi-Fi (README, "honest costs").
- Can run the whole agent itself (option 2): no iOS app, no TestFlight, no Mac at run time.
- Easy to debug: SSH, Python, tcpdump, GStreamer, full UxPlay instead of a port.
- Absolute pointer via any HID descriptor we like, and composite USB with networking if useful.

## Where it is worse

- Flashing is fiddly and risky (many PCB revisions; several UFI001C builds have broken WWAN or LEDs per forum
  reports). The ESP32 flashes from a browser.
- Boots in tens of seconds; larger; USB-A plug needs an adapter.
- Power: iPhone USB-C gives accessories about 4.5 W. The stick with Wi-Fi AP + LTE has not been measured here.
  Turning off the modem when not needed lowers it. Must measure with a USB meter.
- Bluetooth on these sticks is the weakest part (pairing problems and missing modules reported in forums,
  though the 6.12 kernel above has the modules). That matters only for BLE HID mode or stock-app compatibility.
- 2.4 GHz only, same as the ESP32.

## Risks and unknowns to settle on hardware

1. Does the iPhone enumerate the stick's HID gadget and power it without "accessory uses too much power"?
2. Does the absolute mouse report behave the same as on the ESP32 `--abs` build (iOS version dependent)?
3. Does UxPlay on the stick handle the mirroring stream from a current iOS (FairPlay, iOS 18/26) and can we get a
   fresh frame in under ~1 s?
4. CPU and RAM headroom with hostapd + UxPlay + snapshot decoding + (optional) agent loop.
5. WCN3620 BLE peripheral (only if we go for option 3 or BLE HID).

## Licensing

- The repo is MIT, and its AGENTS.md asks anyone who reuses its code to keep the copyright notice and credit
  "ESP32 iPhone Agent by Henry Yuan" in their README and demos. If the POC copies descriptors, protocol code or
  prompts from it, we should do that.
- The AirPlay code there and UxPlay itself are GPL-3. Running UxPlay as a separate program is fine; linking or
  copying its code into our POC makes that part GPL-3.

## Proposed POC scope (for the plan, pending your review)

- **Step 1, hands:** configfs gadget script (absolute mouse + keyboard + consumer), a small Python daemon on the
  stick that speaks the firmware's command lines on TCP, and a Mac-side test that taps, swipes, types and goes Home.
- **Step 2, eyes:** hostapd + avahi + headless UxPlay on the stick, a `snap` endpoint returning a JPEG, latency
  and CPU numbers.
- **Step 3, brain:** a minimal loop on the Mac (Claude vision → command lines), with an option to run the same
  loop on the stick over LTE.
- **Later, optional:** emulate the ESP32 BLE/TCP protocol so the stock iOS app works.

What I can build and test without hardware: the gadget setup script, the daemon (with `/dev/hidg*` replaced by a
fake for unit tests), report encoding checked against the firmware's descriptors, and the Mac-side client. The
on-phone tests need you to have an OpenStick flashed with Debian, an OTG adapter, and an iPhone.

## Questions for you

1. Do you have an OpenStick (which model, already flashed with Debian?) and which iPhone (USB-C or Lightning)?
2. Brain location for the POC: Mac (option 1), the stick itself (option 2), or the stock app (option 3)?
3. Is BLE HID mode (no cable into the phone) in scope, or USB only?

## Sources

- Upstream repo: https://github.com/onehumanbeing/esp32-iphone-agent (files cited above)
- OpenStick-Builder: https://github.com/kinsamanka/OpenStick-Builder
- OpenStick how-to: https://dmitrybrant.com/openstick
- MSM8916 stick notes: https://notes.stavros.io/build-notes/msm8916-lte-stick-linux-port/
- OpenWrt forum thread on MSM8916 sticks: https://forum.openwrt.org/t/uf896-qualcomm-msm8916-lte-router-384mib-ram-2-4gib-flash-android-openwrt/131712?page=7
- Linux USB gadget HID function: https://docs.kernel.org/usb/gadget-testing.html
- Linux configfs gadgets: https://docs.kernel.org/usb/gadget_configfs.html
- postmarketOS kernel package: https://mirror.postmarketos.org/postmarketos/v25.06/aarch64/linux-postmarketos-qcom-msm8916-6.12.1-r2.apk

## Bluetooth root cause investigation (2026-11-29)

Question: why does Bluetooth not work on this stick (UZ801 v3.0)?

| Test | Result |
|---|---|
| HCI link to the Bluetooth controller (inside the WCNSS firmware, over SMD) | Healthy. Every HCI command in a full power-cycle returns Success; advertising is set up correctly (ADV_IND, 0x1812, appearance mouse) |
| Stick receiving (active LE scan, 10 s) | **0** advertising reports. The Mac hears 24–29 BLE devices in the same room |
| Stick transmitting (Mac CoreBluetooth scan while the stick advertises) | Not seen |
| Wi-Fi disconnected / Wi-Fi driver `wcn36xx` unloaded | Still 0 reports (not coexistence) |
| Bluetooth calibration | `persist/.bt_nv.bin` holds only a default BD address (`01 00 06` + 6 bytes): no RF data to load |
| Radio firmware | Stock (`wcnss.mdt` from the stock `modem` partition, identical md5). Also booted the DragonBoard 410c WCNSS firmware from linux-firmware (`CNSS-PR-2-0-1-2-c1-00074`, a board where Bluetooth works): Wi-Fi works, Bluetooth **still** 0 reports and not seen |
| Antenna | Not the cause: the WCN3620 has one shared WLAN/BT RF pin (pin 5, `WL_BT_RFIO`), and Wi-Fi works through it |
| Digital link SoC ↔ WCN3620 | Per the WCN3620 spec, Bluetooth uses its own 3 lines: `BT_DATA` (pin 28), `BT_CTL` (18), `BT_SSBI` (33), the `wcss_bt` pins GPIO 39/47/48 on MSM8916. **Corrected by a second, finer pass:** polling `/sys/kernel/debug/gpio` at about 650 Hz shows the WCNSS firmware *does* mux GPIO 39/47/48 to func1 (6 mA) about 0.9 s into a scan and keeps them there for the whole scan (FM pins 45/46 stay func0). The earlier "never muxed" reading came from sampling too coarsely; the switch back is the firmware parking idle pins. Polling only rarely catches GPIO 39 high and never GPIO 48, even during an LE transmitter test, but without a known-good board that is not interpretable |

Conclusion: the Bluetooth core runs and the firmware drives its link to the RF chip, but the radio never transmits or
receives. Software, firmware, calibration, Wi-Fi coexistence and the antenna are ruled out, so the cause is on the board
side of the RF chip. Possible causes, none proven:
- the three BT lines are not routed;
- the six BT-only supply pins (`VDD_BT_RF_1P3` 3, `VDD_BT_DA_3P3` 4, `VDD_BT_VCO_1P3` 7, `VDD_BT_BB_1P3` 13,
  `VDD_BT_PLL_1P3` 16, `VDD_BT_FM_DIG_1P3` 23) are left unfed;
- the RF chip is a different part than the device tree says. Even a WCN3610 has BT, so this would not by itself mean "no BT".
Confidence that the BT RF path is dead on this unit: high. Confidence that it was left out by design: moderate.
The device tree says `qcom,wcn3620`, but no one has read the chip marking or ID. No one online shows BT working on any UZ801
revision, and the "supported" entries in fork feature matrices cite no evidence. The stock boot image is the generic
Qualcomm one with 23 reference dtbs, so it says nothing about this board.

Definitive check (physical): lift the RF shield next to the 2.4 GHz antenna feed and photograph the ~3.3 x 3.55 mm chip
and the parts around it. Read the marking (WCN3620 / 3620A / 3610 / 3615), and look for empty 0201 capacitor pads at the
BT supply pins (3, 4, 7, 13, 16). The chip is a wafer-level package, so the BT lines themselves cannot be probed.
Second opinion and pin traces are in `/home/user/fable-scratch/` on the stick (poll.py, poll_scan.txt, tx.txt, rx.txt).

No software fix. Options: USB HID (built), or a stick model listed with working Bluetooth by msm8916-openwrt
(ufi001b, ufi003, uf02, hmuf02v5, jz02…; check the PCB marking before buying).

### Third opinion (gpt-6.2-astra, read-only, 2026-11-29)
- The controller's vendor version query (`hcitool cmd 0x3f 0x0000 06`) returns
  `Release 5.01.0 (Build 2003) [PF=00016 BB=2003 LMP=2003 CFG=RAM PHY=0000]`. What `PHY=0000` means isn't documented;
  it needs comparing with a working board. Advertising TX power reads +2 dBm (a setting, not a measurement).
- The live DT supplies for the RF chip (`vddrfa`->s3, `vddpa`->l9, `vdddig`->l5, `vddxo`->l7) match the DragonBoard 410c reference.
  The regulator enable counts show 0 because Linux drops its votes after WCNSS boots, so they prove nothing.
- Qualcomm's MSM8916 Android startup runs `hci_qcomm_init` over SMD and pushes NVM tags, e.g. 83 (LE power class) and 95.
  Mainline `btqcomsmd` sends only a reset and sets the BD address. Neither the firmware swap nor anything else so far tested this.
  Counterpoint: as far as I know, the DragonBoard 410c gets working Bluetooth on mainline Linux with the same btqcomsmd and no NVM push.
- Ranking: a board fault in the BT supply or digital path (moderate), missing host init (low to moderate), a different RF chip (low).
- Next software test: A/B on the same unit and firmware, with the NVM tags pushed vs not, and an independent BLE scanner checking both directions.

### A/B test of Qualcomm's Android Bluetooth setup values (2026-11-29, stock firmware)
- Read the controller's settings first, with NVM read `0xFC0B 00 <tag>`. They already equal what Android's `hci_qcomm_init` sends on MSM8916 (Riva path, default BR/EDR class 1 and LE class 2):
  tag 36 (0x24) = `FF 03 07 09 09 09 00 00 09 09 04 00`, tag 83 (0x53) = `07 07 07`, tag 95 (0x5F) starts with `00 0B`.
- Wrote all three anyway, as Android does. The controller accepted them and read back unchanged. Then power-cycled hci0, which sends an HCI reset.
- After that: LE scan 0 devices, BR/EDR + LE scan 0. The stick advertised as "OSAB"; a 20 s Mac scan saw 55 devices but not the stick.
- So the missing Android setup step is ruled out: the firmware's built-in values already match it. That leaves the board (BT supply, BT lines, or the chip itself).

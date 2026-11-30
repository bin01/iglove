# Setting up the USB stick

The stick is a cheap 4G USB dongle reflashed with Debian ([OpenStick](https://github.com/OpenStick/OpenStick)). Plugged into the iPhone, it acts as a USB mouse and keyboard, which iOS turns into touches through AssistiveTouch. It also runs an AirPlay receiver ([UxPlay](https://github.com/FDH2/UxPlay)) named **iGlove** that receives the phone's screen. The Mac talks to it over your Wi-Fi.

It's faster than iPhone Mirroring and leaves the Mac alone, but setup takes an hour or two and flashing carries a real risk of bricking the dongle. If you only want to try iglove, use iPhone Mirroring (see the README).

## What you need

- An MSM8916 4G dongle that OpenStick supports. iglove was built on a **UZ801 v3.0** (512 MB RAM). UFI001B/C and UFI003 boards should also work; boards differ, so check OpenStick's notes for yours.
- A USB-C (male) to USB-A (female) OTG adapter for a USB-C iPhone. For a Lightning iPhone, use Apple's Lightning to USB 3 Camera Adapter with power connected; the plain adapter can't power the stick.
- A 2.4 GHz Wi-Fi network that the Mac and the phone are also on (the stick has no 5 GHz radio).

## 1. Flash Debian

Follow OpenStick's guide for your board. Back up the modem and persist partitions first: they're unique to each board. iglove was tested with Debian 13 (trixie) and kernel 6.6 (msm8916). The kernel needs the USB HID gadget function (`usb_f_hid`); the standard OpenStick and postmarketOS msm8916 kernels have it.

The rest of this guide assumes the stick's login is `user` with passwordless `sudo`, which is how OpenStick images ship. iglove's services run as `user` and live in `/home/user`.

## 2. Put it on your Wi-Fi

Over the stick's USB network (it shows up as a network adapter when plugged into a computer) or its own hotspot, ssh in and join your Wi-Fi:

```sh
sudo nmcli device wifi connect "YOUR-NETWORK" password "..."
ip -4 addr show wlan0        # note the address
```

Give it a fixed address (a DHCP reservation in your router is easiest), and set up ssh key login from the Mac (`ssh-copy-id user@ADDRESS`).

**Mesh Wi-Fi:** if your network has several access points, the stick may stick to a far one and stall. Pin it to the node nearest the phone: `nmcli -f BSSID,SIGNAL,CHAN dev wifi list`, then `sudo nmcli connection modify "YOUR-NETWORK" 802-11-wireless.bssid NEAREST-BSSID && sudo nmcli connection up "YOUR-NETWORK"`. Undo with `... 802-11-wireless.bssid ""`.

## 3. Install iglove's stick side

From the iglove checkout on the Mac:

```sh
HOST=user@ADDRESS stick/deploy.sh
ssh user@ADDRESS sudo systemctl restart ia-uxplay iad
iglove setup --stick ADDRESS
```

`deploy.sh` installs the packages it needs (python3, uxplay, GStreamer plugins, avahi, uv), installs the daemon (`iad`) and both services, and creates, once per stick:

- an API token, copied to `~/.iglove/stick-token` on the Mac (the stick refuses requests without it);
- a random 4-digit **Screen Mirroring code**, copied to `~/.iglove/airplay-code` and printed. Choose your own with `IA_PIN=1234 HOST=... stick/deploy.sh` on the first deploy.

Run `deploy.sh` again after pulling updates; it keeps the token and the code.

While `iad` runs, the stick's USB port is a mouse and keyboard instead of a network adapter, so reach it over Wi-Fi. Rebooting the stick brings its USB network back until `iad` starts.

## 4. Set up the phone

1. Settings › Accessibility › Touch › AssistiveTouch: on.
2. Plug the stick into the phone with the adapter. The phone powers it; it boots in about 30 seconds.
3. Control Center › Screen Mirroring › **iGlove**, and enter the code from step 3.
4. Keep the phone awake while it's docked: Settings › Display & Brightness › Auto-Lock › Never (if your phone allows it). When the phone locks, iOS suspends USB and stops mirroring, and the stick can't wake it. iglove's keep-awake (`iglove keep-awake on`) nudges the pointer when idle, which helps when Auto-Lock is capped. Low Power Mode forces Auto-Lock to 30 seconds.

`iglove status` should now say `ok: True` with `transport: usb`.

## Notes

- **Bluetooth:** the original ESP32 project can also act as a Bluetooth mouse. On the UZ801 v3.0 the Bluetooth radio doesn't work at the board level (see [research.md](research.md)), so iglove uses USB only. The Bluetooth backend in `stick/iad` is kept for boards where it might work.
- **AssistiveTouch drags stop working:** rarely, taps keep working but swipes don't. Turn AssistiveTouch off and on again.
- **Resources:** UxPlay, GStreamer and the daemon fit in about 200 MB of RAM. Frames are scaled on the stick to 589x1280 JPEGs at 10 fps.

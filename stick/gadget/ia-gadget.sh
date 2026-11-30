#!/bin/sh
# Swap the stick's USB gadget between OpenStick's default "dual" (ECM + RNDIS networking) and "ia",
# a HID-only gadget (mouse + keyboard + consumer control, same report map as the Bluetooth backend).
#   ia-gadget.sh up | down | status
# Not run at boot: a reboot always brings back "dual".
set -eu
G=/sys/kernel/config/usb_gadget/ia
UDC=ci_hdrc.0
PY=/home/user/iad/.venv/bin/python

up() {
  [ -d "$G" ] && { echo "ia gadget already up"; return; }
  systemctl stop usb-gadget.service 2>/dev/null || true
  [ -d /sys/kernel/config/usb_gadget/dual ] && gt rm -rf dual 2>/dev/null || true
  modprobe libcomposite
  modprobe usb_f_hid
  mkdir -p "$G"
  cd "$G"
  echo 0x1209 > idVendor
  echo 0x5151 > idProduct
  echo 0x0100 > bcdDevice
  echo 0x0200 > bcdUSB
  mkdir -p strings/0x409
  echo "OpenStick" > strings/0x409/manufacturer
  echo "iPhone Agent HID" > strings/0x409/product
  cat /etc/machine-id | cut -c1-12 > strings/0x409/serialnumber
  mkdir -p functions/hid.usb0
  echo 0 > functions/hid.usb0/protocol
  echo 0 > functions/hid.usb0/subclass
  echo 9 > functions/hid.usb0/report_length
  "$PY" -c 'import sys; from iad.reports import report_map; sys.stdout.buffer.write(report_map())' \
    > functions/hid.usb0/report_desc
  mkdir -p configs/c.1/strings/0x409
  echo "HID" > configs/c.1/strings/0x409/configuration
  echo 100 > configs/c.1/MaxPower
  echo 0xa0 > configs/c.1/bmAttributes
  ln -s functions/hid.usb0 configs/c.1/
  echo "$UDC" > UDC
  echo "ia gadget up: $(ls /dev/hidg*)"
}

down() {
  if [ -d "$G" ]; then
    cd "$G"
    echo "" > UDC 2>/dev/null || true
    rm -f configs/c.1/hid.usb0
    rmdir configs/c.1/strings/0x409 configs/c.1 functions/hid.usb0 strings/0x409 2>/dev/null || true
    cd /
    rmdir "$G"
  fi
  systemctl start usb-gadget.service
  echo "dual gadget restored"
}

status() {
  ls /sys/kernel/config/usb_gadget/
  echo "udc: $(cat /sys/class/udc/$UDC/state)"
  ls /dev/hidg* 2>/dev/null || true
}

case "${1:-status}" in
  up) up ;;
  down) down ;;
  status) status ;;
  *) echo "usage: $0 up|down|status" >&2; exit 2 ;;
esac

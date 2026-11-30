#!/bin/sh
# Install iglove's stick side over ssh: packages, the daemon (iad) in a venv, the AirPlay receiver service, an API
# token and a Screen Mirroring code (both made once per stick), then copy the token and code to ~/.iglove on this Mac.
#   HOST=user@192.168.1.50 stick/deploy.sh          (any ssh destination; the stick's account must be `user`)
#   IA_PIN=1234 HOST=... stick/deploy.sh             (choose the Screen Mirroring code instead of a random one)
set -eu
HOST=${HOST:?set HOST to the stick ssh destination, e.g. HOST=user@192.168.1.50 stick/deploy.sh}
IA_PIN=${IA_PIN:-}
case "$IA_PIN" in
  "" | [0-9][0-9][0-9][0-9]) ;;
  *) echo "IA_PIN must be exactly 4 digits" >&2; exit 1 ;;
esac
cd "$(dirname "$0")"
ssh "$HOST" 'set -e
  missing=""
  for p in python3 uxplay avahi-daemon gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
           gstreamer1.0-libav bluez; do
    [ "$(dpkg-query -W -f="\${Status}" "$p" 2>/dev/null)" = "install ok installed" ] || missing="$missing $p"
  done
  if [ -n "$missing" ]; then sudo apt-get update -q && sudo apt-get install -y -q $missing; fi
  [ -x ~/.local/bin/uv ] || curl -LsSf https://astral.sh/uv/install.sh | sh'
ssh "$HOST" 'sudo rm -rf ~/iad.new; sudo find ~/iad -path ~/iad/.venv -prune -o -mindepth 1 -maxdepth 1 -print 2>/dev/null | xargs -r sudo rm -rf; mkdir -p ~/iad ~/iad-extra'
COPYFILE_DISABLE=1 tar -C iad --exclude .venv --exclude __pycache__ --exclude .pytest_cache --exclude .ruff_cache -czf - . \
  | ssh "$HOST" 'tar -xzf - -C ~/iad 2>/dev/null'
COPYFILE_DISABLE=1 tar -czf - conf systemd gadget | ssh "$HOST" 'rm -rf ~/iad-extra/* && tar -xzf - -C ~/iad-extra 2>/dev/null'
ssh "$HOST" 'set -e
  cd ~/iad && ~/.local/bin/uv sync -q --no-dev --python /usr/bin/python3
  sudo install -m 644 ~/iad-extra/systemd/*.service /etc/systemd/system/
  [ -f /etc/bluetooth/main.conf.orig ] || sudo cp /etc/bluetooth/main.conf /etc/bluetooth/main.conf.orig
  if ! cmp -s ~/iad-extra/conf/main.conf /etc/bluetooth/main.conf; then
    sudo install -m 644 ~/iad-extra/conf/main.conf /etc/bluetooth/main.conf && sudo systemctl restart bluetooth
  fi
  if ! sudo test -s /etc/iad.env; then
    python3 -c "import secrets; print(\"IAD_TOKEN=\" + secrets.token_hex(32))" | sudo tee /etc/iad.env >/dev/null
    sudo chmod 600 /etc/iad.env
  fi
  if ! sudo grep -q "^IAD_INBOX_TOKEN=" /etc/iad.env; then
    python3 -c "import secrets; print(\"IAD_INBOX_TOKEN=\" + secrets.token_hex(16))" | sudo tee -a /etc/iad.env >/dev/null
  fi
  if ! sudo test -s /etc/ia-uxplay.env; then
    pin="'"${IA_PIN:-}"'"
    [ -n "$pin" ] || pin=$(python3 -c "import secrets; print(secrets.randbelow(9000) + 1000)")
    echo "IA_PIN=$pin" | sudo tee /etc/ia-uxplay.env >/dev/null
    sudo chmod 644 /etc/ia-uxplay.env
  fi
  sudo systemctl daemon-reload
  sudo systemctl enable -q ia-uxplay iad'
# The Mac side reads the token from here (owner-only file).
mkdir -p "$HOME/.iglove" && chmod 700 "$HOME/.iglove"
ssh "$HOST" 'sudo sed -n "s/^IAD_TOKEN=//p" /etc/iad.env' > "$HOME/.iglove/stick-token.tmp"
chmod 600 "$HOME/.iglove/stick-token.tmp" && mv "$HOME/.iglove/stick-token.tmp" "$HOME/.iglove/stick-token"
ssh "$HOST" 'sudo sed -n "s/^IAD_INBOX_TOKEN=//p" /etc/iad.env' > "$HOME/.iglove/inbox-token" && chmod 600 "$HOME/.iglove/inbox-token"
ssh "$HOST" 'sed -n "s/^IA_PIN=//p" /etc/ia-uxplay.env' > "$HOME/.iglove/airplay-code"
echo "deployed. Start it: ssh $HOST sudo systemctl restart ia-uxplay iad"
echo "Screen Mirroring code: $(cat "$HOME/.iglove/airplay-code")"

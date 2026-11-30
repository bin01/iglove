"""`iglove setup`: check what iglove needs on this Mac, save the stick's address, and say what's missing.

Each check prints OK, -- (optional, skipped) or !! (needed), with the fix. Nothing on the phone is touched.
"""

import asyncio
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import httpx

from . import config

PKG = Path(__file__).resolve().parent.parent  # mac/iglove (iglove is installed editable: `uv tool install -e`)
SKILL = PKG / "skill" / "iglove" / "SKILL.md"
SHORTCUT_BUILDER = PKG / "shortcuts" / "build_show.py"
MIRRORING_APP = Path("/System/Applications/iPhone Mirroring.app")


def _line(state: str, what: str, note: str = "") -> None:
    print(f"  {state:<2}  {what}" + (f"\n        {note}" if note else ""))


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if "://" not in url:
        url = "http://" + url
    host = url.split("://", 1)[1]
    if ":" not in host.split("/")[0]:
        url += ":7310"
    return url


def _macos() -> tuple[int, str]:
    ver = platform.mac_ver()[0]
    try:
        return int(ver.split(".")[0]), ver
    except ValueError:
        return 0, ver or "unknown"


def _stick_status(url: str) -> tuple[bool, str]:
    tok = config.stick_token()
    if not tok:
        return False, ("no API token in ~/.iglove/stick-token: run stick/deploy.sh (it creates the token and copies "
                       "it here)")
    try:
        r = httpx.get(url + "/status", headers={"Authorization": f"Bearer {tok}"}, timeout=4)
    except httpx.HTTPError as e:
        return False, f"can't reach {url} ({type(e).__name__}): is the stick powered and on this Wi-Fi?"
    if r.status_code == 401:
        return False, "the stick rejected the token: run stick/deploy.sh again"
    if r.status_code != 200:
        return False, f"HTTP {r.status_code} from {url}/status"
    st = r.json()
    if st.get("udc") != "configured":
        return True, ("reachable, but not connected to the iPhone over USB yet (plug it in, turn on AssistiveTouch)")
    if not st.get("mirror_clients"):
        code = config.airplay_code()
        return True, ("reachable and plugged in; turn on Screen Mirroring: Control Center > Screen Mirroring > iGlove"
                      + (f" (code {code})" if code else ""))
    return True, "reachable, plugged in and receiving the screen"


def _local_model() -> tuple[str, str]:
    from .localmodel import LocalModel

    lm = LocalModel()
    if not lm._ensure_built():
        return "--", "skipped: needs swiftc (Xcode Command Line Tools) and macOS 26 with Apple Intelligence"

    async def probe():
        try:
            return await lm.ask("Reply with the single word OK.", timeout_s=20)
        finally:
            if lm.proc and lm.proc.returncode is None:
                if lm.proc.stdin:
                    lm.proc.stdin.close()
                lm.proc.kill()
                await lm.proc.wait()

    reply = asyncio.run(probe())
    if reply:
        return "OK", "Apple's on-device model answers (used for small decisions, nothing leaves the Mac)"
    return "--", "built, but the on-device model isn't available (turn on Apple Intelligence); iglove works without it"


def build_shortcut() -> Path | None:
    """Build and sign the iglove-show shortcut, then open it so Shortcuts offers to add it (syncs to the phone)."""
    if not SHORTCUT_BUILDER.exists() or not shutil.which("shortcuts"):
        print("  !!  can't build the shortcut here (needs the `shortcuts` command and the iglove source checkout)")
        return None
    r = subprocess.run([sys.executable, str(SHORTCUT_BUILDER)], capture_output=True, text=True, check=False)
    signed = SHORTCUT_BUILDER.parent / "iglove-show.shortcut"
    if r.returncode != 0 or not signed.exists():
        print(f"  !!  building the shortcut failed: {(r.stderr or r.stdout).strip()[:300]}")
        return None
    subprocess.run(["open", str(signed)], check=False)
    print(f"  OK  built {signed.name}; Shortcuts is open: click Add Shortcut. It syncs to the iPhone through iCloud.\n"
          "        On the iPhone, run it once from the Shortcuts app and allow anything it asks.")
    return signed


def connect_claude_code(exe: str) -> None:
    claude = shutil.which("claude")
    if not claude:
        print("  !!  Claude Code isn't installed, so it can't be connected")
        return
    subprocess.run([claude, "mcp", "remove", "-s", "user", "iglove"], capture_output=True, check=False)
    r = subprocess.run([claude, "mcp", "add", "-s", "user", "iglove", "--", exe, "mcp"], capture_output=True,
                       text=True, check=False)
    if r.returncode != 0:
        print(f"  !!  `claude mcp add` failed: {(r.stderr or r.stdout).strip()[:200]}")
        return
    dest = Path.home() / ".claude" / "skills" / "iglove"
    dest.mkdir(parents=True, exist_ok=True)
    if SKILL.exists():
        shutil.copy2(SKILL, dest / "SKILL.md")
    print("  OK  Claude Code: added the iglove MCP server (user scope) and the iglove skill")


def run(stick: str | None, no_stick: bool) -> int:
    """Checks and settings. Returns 0 when iglove has at least one way to reach the phone."""
    settings = config.load_settings()
    if stick:
        settings["stick_url"] = normalize_url(stick)
    elif no_stick:
        settings["stick_url"] = ""
    if stick or no_stick:
        config.save_settings(settings)

    print("iglove setup\n")
    major, ver = _macos()
    _line("OK" if major >= 15 else "!!", f"macOS {ver}",
          "" if major >= 15 else "iglove needs macOS 15 or later (26 or later for the on-device model)")
    claude = shutil.which("claude")
    _line("OK" if claude else "!!", "Claude Code (`claude`)" + (f": {claude}" if claude else ""),
          "" if claude else "tasks (`iglove do`) run `claude -p`: install Claude Code from "
          "https://claude.com/claude-code and sign in by running `claude` once")
    from . import ocr

    _line("OK" if ocr.available() else "!!", "text recognition (Apple Vision)",
          "" if ocr.available() else "reinstall: `uv tool install -e mac/iglove --force`")
    state, note = _local_model()
    _line(state, "on-device model (optional)", note)

    print("\nhow iglove reaches the phone:")
    url = config.stick_url()
    stick_ok = False
    if url:
        stick_ok, note = _stick_status(url)
        _line("OK" if stick_ok else "!!", f"stick at {url}", note)
    else:
        _line("--", "stick: not set up", "have one? `iglove setup --stick http://STICK-ADDRESS:7310` (docs/stick.md)")
    cua = shutil.which("cua-driver")
    mirroring = MIRRORING_APP.exists()
    mirror_ok = bool(cua) and mirroring
    _line("OK" if mirror_ok else "--", "iPhone Mirroring (no stick needed)",
          "ready: open the iPhone Mirroring app and lock the phone. It takes the Mac's pointer while a task runs"
          if mirror_ok else
          ("needs cua-driver (https://github.com/trycua/cua) with Accessibility and Screen Recording permission"
           if mirroring else "this Mac has no iPhone Mirroring app (macOS 15+, not available in every region)"))
    backend = settings.get("backend", "auto")
    print(f"\nbackend: {backend} (change with `iglove backend auto|stick|mirror`)")
    if not (stick_ok or mirror_ok):
        print("\n!! iglove has no way to reach the phone yet: fix the stick or set up iPhone Mirroring (see above).")
        return 1
    if backend == "stick" and not stick_ok:
        print("\n!! backend is `stick` but the stick isn't working (see above): fix it, or `iglove backend auto`.")
        return 1
    if backend == "mirror" and not mirror_ok:
        print("\n!! backend is `mirror` but iPhone Mirroring isn't ready (see above).")
        return 1
    return 0

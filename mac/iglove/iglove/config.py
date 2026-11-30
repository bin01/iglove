"""Where things live. Everything can be overridden with environment variables."""

import os
from pathlib import Path

HOME = Path(os.environ.get("IGLOVE_HOME", Path.home() / ".iglove"))
RUNS = HOME / "runs"
DB = HOME / "runs.db"
LOG = HOME / "iglove.log"

DAEMON_HOST = os.environ.get("IGLOVE_DAEMON_HOST", "127.0.0.1")
DAEMON_PORT = int(os.environ.get("IGLOVE_DAEMON_PORT", "7320"))
DAEMON_URL = os.environ.get("IGLOVE_DAEMON_URL", f"http://{DAEMON_HOST}:{DAEMON_PORT}")

SHOT_HEIGHT = int(os.environ.get("IGLOVE_SHOT_HEIGHT", "1280"))
APPROVAL_TIMEOUT_S = float(os.environ.get("IGLOVE_APPROVAL_TIMEOUT", "600"))
TASK_MODEL = os.environ.get("IGLOVE_TASK_MODEL", "opus")
TASK_EFFORT = os.environ.get("IGLOVE_TASK_EFFORT", "medium")
PLANNER = os.environ.get("IGLOVE_PLANNER", "1") != "0"  # plan once + execute locally before the agent loop


SETTINGS = HOME / "settings.json"
# backend auto: the stick when it's ready, else macOS iPhone Mirroring. stick_url: set by `iglove setup --stick`.
DEFAULT_SETTINGS = {"keep_awake": False, "keep_awake_idle_s": 15, "backend": "auto", "stick_url": ""}


def load_settings() -> dict:
    import json

    try:
        return {**DEFAULT_SETTINGS, **json.loads(SETTINGS.read_text())}
    except (OSError, ValueError):
        return dict(DEFAULT_SETTINGS)


def save_settings(settings: dict) -> None:
    import json

    ensure_home()
    SETTINGS.write_text(json.dumps({k: settings[k] for k in DEFAULT_SETTINGS if k in settings}, indent=2))


def stick_url() -> str | None:
    """The stick's API address: IGLOVE_STICK_URL, else the one `iglove setup --stick` saved. None: no stick."""
    return (os.environ.get("IGLOVE_STICK_URL") or load_settings().get("stick_url") or "").strip() or None


def airplay_code() -> str | None:
    """The stick's Screen Mirroring code, copied from the stick by stick/deploy.sh."""
    try:
        return (HOME / "airplay-code").read_text().strip() or None
    except OSError:
        return None


def stick_token() -> str | None:
    """Token for the stick's API: env first, then the owner-only file that stick/deploy.sh writes."""
    if tok := os.environ.get("IGLOVE_STICK_TOKEN"):
        return tok.strip()
    try:
        return (HOME / "stick-token").read_text().strip() or None
    except OSError:
        return None


def ensure_home() -> None:
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    RUNS.mkdir(mode=0o700, exist_ok=True)

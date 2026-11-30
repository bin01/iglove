"""Apple's on-device model (the iglove-fm helper) as iglove's local decision model: about 0.25 s per answer,
nothing leaves the Mac, no API key. Used for small judgement calls the rules can't make; a confident answer is
still verified on the phone (the label must exist, the screen must change), and an unsure one hands back."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from . import config, trace

HELPER = config.HOME / "iglove-fm"
SOURCE = Path(__file__).resolve().parent.parent / "fm" / "iglove-fm.swift"


class LocalModel:
    def __init__(self):
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()
        self.broken = False

    def _ensure_built(self) -> bool:
        if HELPER.exists():
            return True
        if not SOURCE.exists() or not shutil.which("swiftc"):
            return False
        r = subprocess.run(["swiftc", "-parse-as-library", "-O", str(SOURCE), "-o", str(HELPER)],
                           capture_output=True, text=True, check=False)
        return r.returncode == 0

    async def ask(self, prompt: str, timeout_s: float = 8.0) -> str | None:
        """The model's reply, or None if the helper is unavailable or fails."""
        if self.broken:
            return None
        async with self.lock:
            with trace.span("local model", "model") as at:
                try:
                    if self.proc is None or self.proc.returncode is not None:
                        if not await asyncio.to_thread(self._ensure_built):
                            self.broken = True
                            return None
                        self.proc = await asyncio.create_subprocess_exec(
                            str(HELPER), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
                    assert self.proc.stdin and self.proc.stdout
                    self.proc.stdin.write((json.dumps({"prompt": prompt}) + "\n").encode())
                    await self.proc.stdin.drain()
                    line = await asyncio.wait_for(self.proc.stdout.readline(), timeout_s)
                    out = json.loads(line or b"{}")
                except (OSError, ValueError, TimeoutError):
                    self.proc = None
                    return None
                if "error" in out:
                    self.broken = "unavailable" in out["error"]
                    return None
                at["ms"] = out.get("ms")
                return str(out.get("text", "")).strip()


LOCAL = LocalModel()


async def pick_label(goal: str, wanted: str, screen: str) -> str | None:
    """Which visible label the plan's step means (e.g. "Battery" for "Battery Health" rows), or None."""
    reply = await LOCAL.ask(
        f"Goal: {goal}\nThe plan says to tap: {wanted!r}\nVisible labels on the phone screen:\n{screen}\n"
        "Reply with only the one visible label that means the same thing, copied exactly, or UNSURE.")
    if not reply or "UNSURE" in reply.upper():
        return None
    return reply.strip().strip('"').strip("'")


async def answer(goal: str, screen: str) -> str | None:
    reply = await LOCAL.ask(
        f"Goal: {goal}\nThe phone's final screen shows these lines:\n{screen}\n"
        "Answer the goal in one or two plain sentences using only these lines. If they don't contain the answer,"
        " reply exactly UNKNOWN.")
    if not reply or "UNKNOWN" in reply.upper():
        return None
    return reply

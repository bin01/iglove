"""Async client for the stick's API (iad): command lines, status, newest mirrored frame."""

import httpx

from . import config


class StickError(RuntimeError):
    """The stick refused or failed a command. The message says why in words an agent can act on."""


class StickNotConfigured(StickError):
    """No stick address is set."""


NOT_CONFIGURED = ("No stick is set up. Run `iglove setup --stick http://STICK-ADDRESS:7310` (see docs/stick.md), or "
                  "use iPhone Mirroring instead: `iglove backend mirror`.")


class Stick:
    def __init__(self, url: str | None = None, token: str | None = None):
        url = url or config.stick_url()
        tok = token if token is not None else config.stick_token()
        headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        self.url = url or "(no stick set up)"
        self.configured = bool(url)
        self.http = httpx.AsyncClient(base_url=url or "http://stick.invalid", headers=headers,
                                      timeout=httpx.Timeout(30, connect=4))

    async def _check(self, r: httpx.Response) -> httpx.Response:
        if r.status_code == 401:
            raise StickError("the stick rejected the API token: run stick/deploy.sh to refresh ~/.iglove/stick-token")
        return r

    def _need_url(self) -> None:
        if not self.configured:
            raise StickNotConfigured(NOT_CONFIGURED)

    async def cmd(self, line: str) -> str:
        self._need_url()
        r = await self._check(await self.http.post("/cmd", content=line.encode()))
        reply = r.text.rstrip("\n")
        if reply.startswith("err"):
            raise StickError(f"{line.split(' ')[0]}: {reply[4:]}")
        return reply

    async def snap(self) -> tuple[bytes, int]:
        self._need_url()
        r = await self._check(await self.http.get("/snap"))
        if r.status_code != 200:
            raise StickError(r.text.strip())
        return r.content, int(r.headers.get("X-Frame-Age-Ms", "0"))

    async def act(self, lines: list[str], settle_ms: int, no_change_ms: int, max_ms: int,
                  snap: bool = True) -> tuple[bytes | None, dict, int | None, bytes | None]:
        """Run command lines on the stick, let it wait for the screen to settle, and get the result in the same
        request: (jpeg, or None when snap is False; status; frame age ms; the stick's 24x52 thumbnail)."""
        import base64
        import json

        self._need_url()

        params = {"settle_ms": settle_ms, "no_change_ms": no_change_ms, "max_ms": max_ms, "snap": int(snap)}
        r = await self._check(await self.http.post("/act", params=params, content="\n".join(lines).encode()))
        if r.status_code == 400:
            raise StickError(r.text.strip())
        if r.status_code != 200:
            raise StickError(f"/act failed: HTTP {r.status_code} {r.text[:200]}")
        status = json.loads(r.headers.get("X-Status", "{}"))
        thumb = base64.b64decode(r.headers["X-Thumb"]) if r.headers.get("X-Thumb") else None
        self.last_act_ms = int(r.headers.get("X-Act-Ms", "0") or 0)
        self.last_bytes = len(r.content)
        age = int(r.headers["X-Frame-Age-Ms"]) if r.headers.get("X-Frame-Age-Ms") else None
        jpeg = r.content if r.headers.get("content-type", "").startswith("image/") else None
        return jpeg, status, age, thumb

    async def status(self) -> dict:
        self._need_url()
        r = await self._check(await self.http.get("/status", timeout=5))
        return r.json()

    async def aclose(self) -> None:
        await self.http.aclose()

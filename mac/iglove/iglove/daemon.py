"""iglove: the one process that drives the stick. REST under /v1 (CLI, stdio MCP proxies) and MCP at /mcp."""

import asyncio
import logging

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import config
from .backend import IPhoneError, LocalBackend, _translate, shot_to_json
from .core import Core
from .tools import build_server

log = logging.getLogger("iglove")

STATUS = {"busy": 409, "not_found": 404, "bad_request": 400, "no_mirror": 503, "asleep": 503, "not_plugged": 503,
          "not_ready": 503, "locked": 503, "stick_unreachable": 503, "stick_auth": 503, "no_stick": 503, "no_mirror_window": 503, "no_claude": 503, "stick": 502}


def create_app(core: Core | None = None):
    core = core or Core()
    server = build_server(LocalBackend(core), default_caller="http-mcp")

    def backend(req: Request) -> LocalBackend:
        return LocalBackend(core, req.headers.get("x-caller", "http"), req.headers.get("x-task-id") or None)

    def err(e: Exception) -> JSONResponse:
        ie = e if isinstance(e, IPhoneError) else _translate(e)
        return JSONResponse({"error": str(ie), "code": ie.code}, status_code=STATUS.get(ie.code, 500))

    async def body(req: Request) -> dict:
        try:
            return await req.json()
        except ValueError:
            return {}

    def route(path: str, methods: list[str]):
        def deco(fn):
            async def wrapped(req: Request):
                try:
                    return JSONResponse(await fn(req))
                except Exception as e:  # every failure becomes a JSON error
                    if not isinstance(e, IPhoneError):
                        log.debug("request failed", exc_info=True)
                    return err(e)
            server.custom_route(path, methods)(wrapped)
            return fn
        return deco

    @route("/v1/ping", ["GET"])
    async def ping(req):
        return {"ok": True}

    @route("/v1/health", ["GET"])
    async def health(req):
        return await backend(req).health()

    @route("/v1/screenshot", ["POST"])
    async def screenshot(req):
        return shot_to_json(await backend(req).screenshot())

    @route("/v1/act_many", ["POST"])
    async def act_many(req):
        b = await body(req)
        result, shot = await backend(req).act_many(list(b["steps"]), bool(b.get("screenshot", True)))
        return {"result": result, "shot": shot_to_json(shot)}

    @route("/v1/screen_text", ["POST"])
    async def screen_text(req):
        return {"text": await backend(req).screen_text()}

    @route("/v1/act", ["POST"])
    async def act(req):
        b = await body(req)
        result, shot = await backend(req).act(b["action"], b.get("args", {}), bool(b.get("screenshot", True)))
        return {"result": result, "shot": shot_to_json(shot)}

    @route("/v1/tasks", ["POST"])
    async def start(req):
        b = await body(req)
        return await backend(req).start_task(b["goal"], float(b.get("wait_s", 0)), bool(b.get("reuse", True)))

    @route("/v1/tasks/{task_id}", ["GET"])
    async def task(req):
        return await backend(req).task_status(req.path_params["task_id"], float(req.query_params.get("wait_s", 0)))

    @route("/v1/tasks/{task_id}/stop", ["POST"])
    async def stop(req):
        return await backend(req).stop_task(req.path_params["task_id"])

    @route("/v1/approvals", ["GET"])
    async def approvals(req):
        return {"approvals": await backend(req).pending_approvals()}

    @route("/v1/approvals/request", ["POST"])
    async def request_approval(req):
        return {"status": await backend(req).request_approval((await body(req))["question"])}

    @route("/v1/approvals/{approval_id}", ["POST"])
    async def decide(req):
        return await backend(req).decide(req.path_params["approval_id"], (await body(req)).get("decision", ""))

    @route("/v1/settings", ["GET", "POST"])
    async def settings(req):
        if req.method == "POST":
            return core.set_settings(**(await body(req)))
        return dict(core.settings)

    @route("/v1/runs", ["GET"])
    async def runs(req):
        return {"runs": await backend(req).runs(int(req.query_params.get("limit", 20)))}

    @route("/v1/runs/{run_id}", ["GET"])
    async def run(req):
        return await backend(req).run_detail(req.path_params["run_id"])

    return server.streamable_http_app(host=config.DAEMON_HOST)


def _warm_ocr() -> None:
    """Load the text-recognition model now rather than on an agent's first tap_text."""
    try:
        import io

        from PIL import Image

        from . import ocr

        if ocr.available():
            buf = io.BytesIO()
            Image.new("RGB", (64, 32), "white").save(buf, "JPEG")
            ocr.recognize(buf.getvalue(), accurate=True)
            ocr.recognize(buf.getvalue(), accurate=False)
    except Exception:
        log.debug("OCR warm-up failed", exc_info=True)


def serve(host: str = config.DAEMON_HOST, port: int = config.DAEMON_PORT) -> None:
    config.ensure_home()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    async def main() -> None:
        core = Core()
        asyncio.get_running_loop().run_in_executor(None, _warm_ocr)
        loop_task = asyncio.create_task(core.keep_awake_loop())
        server = uvicorn.Server(uvicorn.Config(create_app(core), host=host, port=port, log_level="warning"))
        try:
            await server.serve()
        finally:
            loop_task.cancel()

    asyncio.run(main())

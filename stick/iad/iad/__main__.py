import argparse
import asyncio
import logging
import os

from .commands import Runner
from .http import Api, latest_frame, mirror_clients


async def serve(args: argparse.Namespace) -> None:
    if args.backend == "ble":
        from .backend_ble import BleHid

        sink = BleHid(name=args.name)
    else:
        from .backend_usb import UsbHid

        sink = UsbHid(args.hidg)
    await sink.start()
    runner = Runner(sink, pointer=args.pointer)

    async def status() -> dict:
        frame = latest_frame()
        frame_age = int(frame[1] * 1000) if frame else None
        return {"backend": sink.transport, "pointer": runner.pointer, "ready": sink.not_ready() or "ok",
                "frame_age_ms": frame_age, "mirror_clients": mirror_clients(), **(await sink.status())}

    token = os.environ.get("IAD_TOKEN", "").strip()
    if not token:
        logging.getLogger("iad").warning("IAD_TOKEN is not set: the API is open to the whole network")
    api = Api(runner.run, status, token)
    api.inbox_token = os.environ.get("IAD_INBOX_TOKEN", "").strip() or None
    server = await asyncio.start_server(api.handle, args.host, args.port)
    logging.getLogger("iad").info("listening on %s:%d (%s, pointer %s)", args.host, args.port, args.backend, args.pointer)
    async with server:
        await server.serve_forever()


def main() -> None:
    p = argparse.ArgumentParser(prog="iad")
    p.add_argument("--backend", choices=["ble", "usb"], default="ble")
    p.add_argument("--pointer", choices=["abs", "rel"], default="abs")
    p.add_argument("--name", default="iGlove")
    p.add_argument("--hidg", default="/dev/hidg0")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=7310)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(serve(args))


if __name__ == "__main__":
    main()

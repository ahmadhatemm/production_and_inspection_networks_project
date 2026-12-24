"""The operator side: HTTP commands and the WebSocket event stream on one port (default 8080).

  POST /api/v1/batch/start | batch/pause | batch/resume | batch/stop | config/inspection | mode | fault/clear
  POST /api/v1/benchmark/start | benchmark/stop
  GET  /api/v1/status
  GET  /api/v1/batch/report
  GET  /ws                       (WebSocket, gateway to dashboard only)

The dashboard is a web page, so every response carries CORS headers and OPTIONS requests are answered.
If a UI folder is given, its files are served from the same port (open http://<gateway-ip>:8080/).
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import TYPE_CHECKING, Optional

from aiohttp import WSMsgType, web

from .engine import COMMAND_NAMES

if TYPE_CHECKING:
    from .app import Gateway

CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "600",
}


def dumps(obj: dict) -> str:
    return json.dumps(obj, separators=(",", ":"))


@web.middleware
async def cors_middleware(request: web.Request, handler):
    if request.method == "OPTIONS":
        return web.Response(status=204, headers=CORS)
    try:
        response = await handler(request)
    except web.HTTPException as e:
        e.headers.update(CORS)
        raise
    response.headers.update(CORS)
    return response


def build_app(gw: "Gateway", ui_dir: Optional[str] = None) -> web.Application:
    app = web.Application(middlewares=[cors_middleware], client_max_size=4 * 1024 * 1024)

    def reply(status: int, body: dict) -> web.Response:
        return web.Response(status=status, text=dumps(body), content_type="application/json")

    async def command(request: web.Request, name: str) -> web.Response:
        status, out = gw.run_command(name, await request.read(), f"POST {request.path}")
        return reply(status, out)

    async def status(request: web.Request) -> web.Response:
        return reply(200, gw.engine.status(gw.now()))

    async def report(request: web.Request) -> web.Response:
        code, out = gw.engine.get_report()
        return reply(code, out)

    async def ota_firmware(request: web.Request) -> web.Response:
        if gw.ota_bin_bytes is None:
            return reply(404, {"ok": False, "error": "no OTA firmware staged on gateway"})
        return web.Response(
            status=200,
            body=gw.ota_bin_bytes,
            content_type="application/octet-stream",
            headers={"X-Firmware-SHA256": gw.ota_bin_sha256},
        )

    async def ota_upload(request: web.Request) -> web.Response:
        data = await request.read()
        if len(data) < 1024:
            return reply(400, {"ok": False, "error": "firmware binary too small"})
        gw.set_ota_bytes(data)
        gw.log("SYS", f"OTA firmware uploaded ({len(data)} bytes, sha256={gw.ota_bin_sha256[:16]}...)")
        return reply(200, {"ok": True, "size": len(data), "sha256": gw.ota_bin_sha256})

    async def ota_update(request: web.Request) -> web.Response:
        raw = await request.read()
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return reply(400, {"ok": False, "error": "invalid JSON"})
        url = body.get("url")
        version = str(body.get("version") or "ota")
        sha256 = str(body.get("sha256") or "")
        if not url:
            if gw.ota_bin_bytes is None:
                return reply(400, {"ok": False, "error": "no url provided and no firmware staged"})
            host = request.host
            url = f"http://{host}/ota/firmware.bin"
            sha256 = gw.ota_bin_sha256
        msg = {"type": "OTA_UPDATE", "url": url, "version": version}
        if sha256:
            msg["sha256"] = sha256
        payload = dumps(msg).encode("utf-8")
        if not gw.send_b(payload):
            return reply(503, {"ok": False, "error": "ESP32 B is not connected"})
        gw.ota_status = {"status": "triggered", "version": version, "url": url}
        gw.log("B-TX", f"OTA_UPDATE version={version} url={url}")
        return reply(200, {"ok": True, "sent": msg, "transport": gw.b_transport})

    async def ota_status(request: web.Request) -> web.Response:
        return reply(200, {
            "connected": gw.engine.b.connected,
            "fw": gw.engine.b_fw,
            "wake_count": gw.engine.b_wake_count,
            "transport": gw.b_transport,
            "encrypted": gw.cfg.encrypt_b or (gw.b_transport == "relay"),
            "relay_connected": gw.relay.connected() if gw.relay is not None else False,
            "ota_staged_bytes": len(gw.ota_bin_bytes) if gw.ota_bin_bytes else 0,
            "ota_status": gw.ota_status,
            "last_sleep": gw.last_sleep,
        })

    async def trigger_sleep(request: web.Request) -> web.Response:
        raw = await request.read()
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return reply(400, {"ok": False, "error": "invalid JSON"})
        reason = str(body.get("reason") or "sensor_fault")
        sleep_s = int(body.get("sleep_s", 8))
        msg = {"type": "FAULT_SLEEP", "reason": reason, "sleep_s": max(2, min(sleep_s, 300))}
        if not gw.send_b(dumps(msg).encode("utf-8")):
            return reply(503, {"ok": False, "error": "ESP32 B is not connected"})
        gw.log("B-TX", f"FAULT_SLEEP reason={reason} sleep_s={msg['sleep_s']}")
        return reply(200, {"ok": True, "sent": msg})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=15)
        await ws.prepare(request)
        queue: asyncio.Queue = asyncio.Queue(maxsize=2000)
        gw.log("SYS", f"WebSocket client connected from {request.remote}")
        queue.put_nowait(dumps(gw.engine.status(gw.now())))          # contract: a status immediately on connect
        fault = gw.engine.fault_message()
        if fault is not None:                                        # a late-joining dashboard still learns why
            queue.put_nowait(dumps(fault))
        gw.clients.add(queue)

        async def drain_incoming() -> None:                          # v1: the socket is one-way, anything received is ignored
            async for msg in ws:
                if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                    break

        reader_task = asyncio.ensure_future(drain_incoming())
        try:
            while not reader_task.done():
                try:
                    text = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                await ws.send_str(text)
        except (ConnectionError, RuntimeError):
            pass
        finally:
            gw.clients.discard(queue)
            reader_task.cancel()
            await ws.close()
            gw.log("SYS", "WebSocket client disconnected")
        return ws

    def make_handler(name: str):
        async def handler(request: web.Request) -> web.Response:
            return await command(request, name)
        return handler

    for name in sorted(COMMAND_NAMES):
        app.router.add_post("/api/v1/" + name, make_handler(name))
    app.router.add_get("/api/v1/status", status)
    app.router.add_get("/api/v1/batch/report", report)
    app.router.add_get("/ota/firmware.bin", ota_firmware)
    app.router.add_post("/api/v1/ota/upload", ota_upload)
    app.router.add_post("/api/v1/ota/update", ota_update)
    app.router.add_get("/api/v1/ota/status", ota_status)
    app.router.add_post("/api/v1/esp32b/sleep", trigger_sleep)
    app.router.add_get("/ws", websocket)

    if ui_dir:
        ui_dir = os.path.abspath(ui_dir)

        async def index(request: web.Request) -> web.FileResponse:
            return web.FileResponse(os.path.join(ui_dir, "index.html"))

        app.router.add_get("/", index)
        app.router.add_static("/", ui_dir, follow_symlinks=False)    # added last so it never shadows the API
    return app

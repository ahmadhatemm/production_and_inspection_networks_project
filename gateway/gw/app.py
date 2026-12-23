"""Wires the engine to the real world: serial port, TCP server, HTTP/WebSocket server, clock, log files.

One asyncio thread runs everything. A 5 ms ticker polls the serial port and calls engine.tick(); TCP and HTTP
events arrive as callbacks on the same thread, so the engine is never entered twice at once.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from typing import Optional

from aiohttp import web

from . import bench_links as bl
from .bench import run_benchmark
from .config import Config
from .engine import Engine
from .evidence import Evidence
from .links import BServer, SerialLink
from .server import build_app, dumps


def _reject_constant(name: str):
    raise ValueError(f"{name} is not valid JSON")


class _IO:
    """What the engine uses to reach the outside world (see the docstring of engine.py)."""

    def __init__(self, gw: "Gateway") -> None:
        self.gw = gw

    def send_a(self, frame: bytes) -> bool:
        return self.gw.serial.write(frame)

    def send_b(self, body: bytes) -> bool:
        return self.gw.bserver.send(body)

    def close_b(self) -> None:
        self.gw.bserver.close_current()

    def a_open(self) -> bool:
        return self.gw.serial.is_open

    def emit(self, msg: dict) -> None:
        self.gw.broadcast(msg)

    def start_benchmark(self, cmd_id: int, spec: dict) -> None:
        self.gw.bench_task = asyncio.ensure_future(self.gw.benchmark(spec))

    def stop_benchmark(self) -> None:
        self.gw.bench_stop.set()

    def log(self, tag: str, text: str) -> None:
        self.gw.evidence.log(tag, text)

    def wall_ms(self) -> int:
        return int(time.time() * 1000)


class Gateway:
    def __init__(self, cfg: Config, serial_port: Optional[str], ui_dir: Optional[str] = None,
                 log_dir: Optional[str] = None, verbose: bool = False, console: bool = True) -> None:
        self.cfg = cfg
        self.ui_dir = ui_dir
        self.t0 = time.monotonic()
        self.evidence = Evidence(log_dir, verbose=verbose, console=console)
        self.engine = Engine(cfg, _IO(self))
        self.serial = SerialLink(serial_port, cfg.serial_baud, self.log)
        self.bserver = BServer(cfg.b_host, cfg.b_port, cfg.tcp_max_body,
                               on_message=self._on_b_message, on_closed=self._on_b_closed, log=self.log)
        self.clients: set = set()                  # one queue per connected WebSocket
        self.mqtt = None                           # the MqttBridge, if a broker was given
        self.bench_stop = threading.Event()
        self.bench_task: Optional[asyncio.Task] = None
        self.bench_folder = os.path.join(log_dir or ".", "benchmark")
        self._runner: Optional[web.AppRunner] = None
        self._ticker: Optional[asyncio.Task] = None
        self.http_port = cfg.http_port             # the real port once started (useful when 0 was asked for)

    # ---- small helpers -----------------------------------------------------------

    def now(self) -> int:
        """Milliseconds on a monotonic clock, from the start of the gateway."""
        return int((time.monotonic() - self.t0) * 1000)

    def log(self, tag: str, text: str) -> None:
        self.evidence.log(tag, text)

    def broadcast(self, msg: dict) -> None:
        if self.mqtt is not None:
            self.mqtt.publish(msg)
        text = dumps(msg)
        for q in list(self.clients):
            try:
                q.put_nowait(text)
            except asyncio.QueueFull:              # a dashboard that stopped reading must not slow the gateway
                self.clients.discard(q)
                self.log("SYS", "WebSocket client dropped: it was not reading")

    def run_command(self, name: str, raw: bytes, source: str) -> tuple[int, dict]:
        """One operator command, from HTTP or MQTT. Both use the same checks and the same log."""
        self.log("OP-RX", f"{source} {raw.decode('utf-8', 'replace')}")
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError):
            status, out = 400, {"ok": False, "cmd_id": None,
                                "error": {"code": "MALFORMED", "message": "the request body is not valid JSON"}}
        else:
            status, out = self.engine.handle_command(name, body, self.now())
        self.log("OP-TX", f"{status} {dumps(out)}")
        return status, out

    # ---- benchmark mode (Milestone 2) --------------------------------------------

    def make_link(self, transport: str):
        """The link object for one protocol."""
        c = self.cfg
        if transport == "serial":
            if self.serial.port is None:
                raise RuntimeError("start the gateway with --serial")
            return bl.SerialLink(self.serial.port, c.serial_baud)
        if transport in ("mqtt_qos0", "mqtt_qos1"):
            if not c.mqtt_host:
                raise RuntimeError("start the gateway with --mqtt")
            return bl.MqttLink(c.mqtt_host, c.mqtt_port, c.mqtt_user, c.mqtt_password, qos=int(transport[-1]))
        ip = c.bench_b_ip or self.bserver.peer_ip
        if not ip:
            raise RuntimeError("ESP32 B has not connected yet, so its address is unknown")
        if transport == "tcp":
            return bl.TcpLink(ip, c.bench_tcp_port)
        if transport == "udp":
            return bl.UdpLink(ip, c.bench_udp_port)
        return bl.ModbusLink(ip, c.bench_modbus_port)

    async def benchmark(self, spec: dict) -> None:
        """Runs the benchmark in a second thread, so the gateway keeps answering meanwhile."""
        loop = asyncio.get_running_loop()

        def on_result(result: dict) -> None:       # called in the second thread
            msg = {"v": 1, "type": "benchmark_result", "ts": int(time.time() * 1000), **result}
            loop.call_soon_threadsafe(self.log, "BENCH", dumps(result))
            loop.call_soon_threadsafe(self.broadcast, msg)

        self.bench_stop.clear()
        if spec["transport"] in ("serial", "all"):
            self.serial.pause()                    # the benchmark needs the COM port for itself
        error = None
        try:
            await asyncio.to_thread(run_benchmark, self.make_link, spec, self.bench_folder, on_result, self.bench_stop)
        except Exception as e:
            error = str(e)
        self.serial.paused = False
        self.engine.benchmark_done(error)

    # ---- callbacks from the TCP server -------------------------------------------

    def _on_b_message(self, body: bytes) -> None:
        self.engine.on_b_message(body, self.now())

    def _on_b_closed(self) -> None:
        self.engine.on_b_closed(self.now())

    # ---- running -----------------------------------------------------------------

    async def start(self) -> None:
        self.log("SYS", f"gateway starting (serial={self.serial.port or 'none'}, http={self.cfg.http_port}, "
                        f"esp32_b tcp={self.cfg.b_port}); evidence log: {self.evidence.path or 'not written'}")
        await self.bserver.start()
        app = build_app(self, self.ui_dir)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.cfg.http_host, self.cfg.http_port)
        await site.start()
        sockets = getattr(site._server, "sockets", None) or []
        if sockets:
            self.http_port = sockets[0].getsockname()[1]
        self.log("SYS", f"operator API on http://{self.cfg.http_host}:{self.http_port}  (WebSocket ws://...:{self.http_port}/ws)"
                        + (f"; dashboard files from {self.ui_dir}" if self.ui_dir else ""))
        if self.cfg.mqtt_host:
            from .mqtt_bridge import MqttBridge    # only needs paho-mqtt when MQTT is used
            self.mqtt = MqttBridge(self.cfg, asyncio.get_running_loop(), self.run_command, self.log)
            self.mqtt.start()
        self._ticker = asyncio.ensure_future(self._tick_loop())

    async def stop(self) -> None:
        self.bench_stop.set()
        if self.bench_task is not None:
            await self.bench_task                  # it stops within about a second
        if self.mqtt is not None:
            self.mqtt.stop()
        if self._ticker is not None:
            self._ticker.cancel()
            try:
                await self._ticker
            except (asyncio.CancelledError, Exception):
                pass
        await self.bserver.stop()
        if self._runner is not None:
            await self._runner.cleanup()
        self.serial.close()
        self.log("SYS", "gateway stopped")
        self.evidence.close()

    async def run_forever(self) -> None:
        await self.start()
        try:
            await asyncio.Event().wait()
        finally:
            await self.stop()

    async def _tick_loop(self) -> None:
        c = self.cfg
        next_status = 0
        while True:
            try:
                now = self.now()
                self.serial.ensure_open(now)
                frames, drops = self.serial.poll()
                for _ in range(drops):
                    self.engine.note_a_slip_drop()
                for raw in frames:
                    self.engine.on_a_frame(raw, now)
                self.engine.tick(now)
                dirty = self.engine.take_dirty()
                if dirty or now >= next_status:    # on every change, and at least every status_period_ms
                    self.broadcast(self.engine.status(now))
                    next_status = now + c.status_period_ms
            except Exception as e:                 # a bug must show up in the evidence, not silently stop the gateway
                self.log("SYS", f"INTERNAL ERROR in the gateway loop: {type(e).__name__}: {e}")
                import traceback
                self.log("SYS", traceback.format_exc().replace("\n", " | "))
            await asyncio.sleep(c.poll_ms / 1000)

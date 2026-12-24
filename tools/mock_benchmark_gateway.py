#!/usr/bin/env python3
"""MCT 431 — Local Mock Benchmark Gateway for HMI Testing (Person 2 / Yousef).

Serves src/static/ and emulates the Gateway HTTP/WS API so the Milestone 2
Benchmark Results Panel, Side-by-Side Comparison table, and Export Benchmark CSV
button can be verified locally without ESP32 hardware or an MQTT broker.

Usage:
    python tools/mock_benchmark_gateway.py
    python tools/mock_benchmark_gateway.py --port 8081
Then open http://localhost:8081/ in your browser, click "Benchmark", and click "Start Batch".
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import time
from aiohttp import WSMsgType, web


class MockBenchmarkGateway:
    def __init__(self, ui_dir: str) -> None:
        self.ui_dir = os.path.abspath(ui_dir)
        self.clients: set[asyncio.Queue] = set()
        self.state = "idle"
        self.mode = "production"
        self.transport_cycle = ["HTTP/WS", "MQTT"]
        self.run_index = 0
        self.params = {"cycle_time_ms": 200, "inspect_time_ms": 150, "N": 5, "K": 2}
        self.batch = {"target": 0, "produced": 0, "queued": 0, "inspected": 0, "accepted": 0, "rejected": 0}
        self.last_report: dict | None = None
        self.last_benchmark: dict | None = None

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def current_transport(self) -> str:
        return self.transport_cycle[self.run_index % len(self.transport_cycle)]

    def status_payload(self) -> dict:
        return {
            "v": 1,
            "type": "status",
            "ts": self.now_ms(),
            "state": self.state,
            "mode": self.mode,
            "transport": self.current_transport(),
            "batch": dict(self.batch),
            "queue": {"depth": self.batch["queued"], "capacity": 5, "blocked": self.batch["queued"] >= 5},
            "params": dict(self.params),
            "devices": {
                "esp32_a": {"connected": True, "heartbeat_age_ms": random.randint(80, 420)},
                "esp32_b": {"connected": True, "heartbeat_age_ms": random.randint(90, 460)},
            },
        }

    def broadcast(self, msg: dict) -> None:
        raw = json.dumps(msg, separators=(",", ":"))
        for q in list(self.clients):
            if not q.full():
                q.put_nowait(raw)

    async def status_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            self.broadcast(self.status_payload())

    async def simulate_run(self, cmd_id: int, target_parts: int, cycle_ms: int, inspect_ms: int) -> None:
        self.state = "running"
        self.params["cycle_time_ms"] = cycle_ms
        self.params["inspect_time_ms"] = inspect_ms
        self.batch = {"target": target_parts, "produced": 0, "queued": 0, "inspected": 0, "accepted": 0, "rejected": 0}
        self.broadcast(self.status_payload())
        self.broadcast({"v": 1, "type": "cmd_event", "cmd_id": cmd_id, "cmd": "batch/start", "stage": "completed", "ts": self.now_ms()})

        # Fast-forward simulated parts for quick UI verification
        steps = min(target_parts, 10)
        for i in range(1, steps + 1):
            if self.state != "running":
                return
            await asyncio.sleep(0.15)
            verdict = "FAIL" if ((i + self.params["K"]) % self.params["N"]) == 0 else "PASS"
            self.batch["produced"] = i
            self.batch["inspected"] = i
            if verdict == "PASS":
                self.batch["accepted"] += 1
            else:
                self.batch["rejected"] += 1
            self.broadcast({
                "v": 1,
                "type": "part_event",
                "part_id": i,
                "job_id": 1000 + i,
                "stage": "completed",
                "verdict": verdict,
                "ts": self.now_ms(),
            })
            self.broadcast(self.status_payload())

        # Scale counts to target_parts if truncated for fast demo
        if steps < target_parts:
            rem = target_parts - steps
            rem_fail = sum(1 for pid in range(steps + 1, target_parts + 1) if ((pid + self.params["K"]) % self.params["N"]) == 0)
            self.batch["produced"] = target_parts
            self.batch["inspected"] = target_parts
            self.batch["rejected"] += rem_fail
            self.batch["accepted"] += (rem - rem_fail)

        duration_ms = target_parts * max(cycle_ms, 10)
        self.last_report = {
            "v": 1,
            "type": "batch_complete",
            "ts": self.now_ms(),
            "target": target_parts,
            "produced": self.batch["produced"],
            "inspected": self.batch["inspected"],
            "accepted": self.batch["accepted"],
            "rejected": self.batch["rejected"],
            "duration_ms": duration_ms,
        }

        if self.mode == "benchmark":
            transport = self.current_transport()
            is_mqtt = transport == "MQTT"
            avg_lat = round(random.uniform(15.0, 21.0) if is_mqtt else random.uniform(25.0, 32.0), 2)
            max_lat = round(avg_lat + random.uniform(12.0, 24.0), 2)
            jitter = round(random.uniform(2.5, 4.5) if is_mqtt else random.uniform(5.0, 8.0), 2)
            tput = round(random.uniform(4.95, 5.25) if is_mqtt else random.uniform(4.65, 4.95), 2)
            retries = 0 if is_mqtt else random.choice([0, 1])

            bm = {
                "v": 1,
                "type": "benchmark_result",
                "ts": self.now_ms(),
                "transport": transport,
                "target_parts": target_parts,
                "cycle_time_ms": cycle_ms,
                "inspect_time_ms": inspect_ms,
                "avg_latency_ms": avg_lat,
                "max_latency_ms": max_lat,
                "jitter_ms": jitter,
                "throughput_pps": tput,
                "retries": retries,
                "dropped": 0,
            }
            self.last_benchmark = bm
            self.last_report["benchmark"] = bm
            self.broadcast(bm)
            self.run_index += 1
        else:
            self.broadcast(self.last_report)

        self.state = "idle"
        self.broadcast(self.status_payload())

    def build_app(self) -> web.Application:
        app = web.Application()

        async def handle_cmd(request: web.Request) -> web.Response:
            name = request.match_info["name"]
            body = await request.json()
            cmd_id = body.get("cmd_id", 1)

            if name == "mode":
                self.mode = body.get("mode", "production")
                self.broadcast({"v": 1, "type": "cmd_event", "cmd_id": cmd_id, "cmd": "mode", "stage": "completed", "ts": self.now_ms()})
                self.broadcast(self.status_payload())
            elif name == "config/inspection":
                self.params["N"] = int(body.get("N", 5))
                self.params["K"] = int(body.get("K", 2))
                self.broadcast({"v": 1, "type": "cmd_event", "cmd_id": cmd_id, "cmd": name, "stage": "completed", "ts": self.now_ms()})
                self.broadcast(self.status_payload())
            elif name == "batch/start":
                asyncio.create_task(
                    self.simulate_run(
                        cmd_id,
                        int(body.get("target_parts", 20)),
                        int(body.get("cycle_time_ms", 200)),
                        int(body.get("inspect_time_ms", 150)),
                    )
                )
            elif name == "benchmark/start":        # the dashboard's Start Benchmark button: one simulated run
                asyncio.create_task(self.simulate_run(cmd_id, 20, 200, 150))
            elif name == "batch/stop":
                self.state = "idle"
                self.broadcast({"v": 1, "type": "cmd_event", "cmd_id": cmd_id, "cmd": name, "stage": "completed", "ts": self.now_ms()})
                self.broadcast(self.status_payload())
            elif name == "batch/pause":
                self.state = "paused"
                self.broadcast({"v": 1, "type": "cmd_event", "cmd_id": cmd_id, "cmd": name, "stage": "completed", "ts": self.now_ms()})
                self.broadcast(self.status_payload())
            elif name == "batch/resume":
                self.state = "running"
                self.broadcast({"v": 1, "type": "cmd_event", "cmd_id": cmd_id, "cmd": name, "stage": "completed", "ts": self.now_ms()})
                self.broadcast(self.status_payload())
            elif name == "fault/clear":
                self.state = "idle"
                self.broadcast({"v": 1, "type": "cmd_event", "cmd_id": cmd_id, "cmd": name, "stage": "completed", "ts": self.now_ms()})
                self.broadcast(self.status_payload())

            return web.json_response({"ok": True, "cmd_id": cmd_id, "duplicate": False})

        async def handle_status(_: web.Request) -> web.Response:
            return web.json_response(self.status_payload())

        async def handle_report(_: web.Request) -> web.Response:
            if not self.last_report:
                return web.json_response({"error": {"code": "NO_REPORT", "message": "No batch completed yet"}}, status=404)
            return web.json_response(self.last_report)

        async def handle_ws(request: web.Request) -> web.WebSocketResponse:
            ws = web.WebSocketResponse(heartbeat=15)
            await ws.prepare(request)
            q: asyncio.Queue = asyncio.Queue(maxsize=500)
            q.put_nowait(json.dumps(self.status_payload(), separators=(",", ":")))
            self.clients.add(q)

            async def drain() -> None:
                async for msg in ws:
                    if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                        break

            reader = asyncio.ensure_future(drain())
            try:
                while not reader.done():
                    try:
                        text = await asyncio.wait_for(q.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    await ws.send_str(text)
            finally:
                self.clients.discard(q)
                reader.cancel()
                await ws.close()
            return ws

        async def handle_index(_: web.Request) -> web.FileResponse:
            return web.FileResponse(os.path.join(self.ui_dir, "index.html"))

        app.router.add_post("/api/v1/{name:.+}", handle_cmd)
        app.router.add_get("/api/v1/status", handle_status)
        app.router.add_get("/api/v1/batch/report", handle_report)
        app.router.add_get("/ws", handle_ws)
        app.router.add_get("/", handle_index)
        app.router.add_static("/", self.ui_dir, follow_symlinks=False)

        async def start_bg(_app: web.Application) -> None:
            _app["status_task"] = asyncio.create_task(self.status_loop())

        async def stop_bg(_app: web.Application) -> None:
            _app["status_task"].cancel()

        app.on_startup.append(start_bg)
        app.on_cleanup.append(stop_bg)
        return app


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock Gateway for testing Milestone 2 Benchmark HMI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument(
        "--ui-dir",
        default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "static"),
    )
    args = parser.parse_args()

    gw = MockBenchmarkGateway(args.ui_dir)
    print(f"Mock Benchmark Gateway running at http://{args.host}:{args.port}/ (UI: {gw.ui_dir})")
    web.run_app(gw.build_app(), host=args.host, port=args.port, print=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

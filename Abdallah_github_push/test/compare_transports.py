"""Automated HTTP/WS vs. MQTT Transport Comparison Harness (Person 3).

Runs identical batch settings over HTTP/WS and MQTT, validates the 3-stage
command lifecycle, records monotonic-timer metrics, and exports CSV reports
ready for Person 2 (Yousef) to plot.

Modes:
  --mode mock  Runs against an in-process mock HTTP/WS Gateway and mock MQTT
               broker (default — works right now with zero hardware).
  --mode live  Runs against the real Gateway (HTTP/WS) and MQTT broker once
               Person 1 finishes the Milestone 2 Gateway integration.

Examples:
  python tests/compare_transports.py --mode mock --target-parts 10
  python tests/compare_transports.py --mode live --host 192.168.1.10 --http-port 8081 --mqtt-port 1883 --mqtt-user operator --mqtt-pass secret
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import statistics
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from aiohttp import web

# Allow importing operator_client.py from the parent folder
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from operator_client import DEFAULT_MQTT_TOPICS, OperatorClient


# ======================================================================
# In-process Mock MQTT Broker & Mock Gateway (for offline verification)
# ======================================================================

class InMemoryMqttBroker:
    """Minimal pub/sub broker supporting auth, validation, and duplicate tracking."""

    def __init__(self, valid_users: Optional[Dict[str, str]] = None, simulate_latency_ms: float = 2.0) -> None:
        self.valid_users = valid_users or {"operator": "secret"}
        self.simulate_latency_ms = simulate_latency_ms
        self._subs: Dict[str, List[Callable[[str, str], None]]] = {}
        self._seen_cmd_ids: set[int] = set()
        self.rejected_unauthorized = 0
        self.rejected_malformed = 0

    def subscribe(self, topic: str, callback: Callable[[str, str], None]) -> None:
        self._subs.setdefault(topic, []).append(callback)

    def _emit(self, topic: str, payload: str) -> None:
        for cb in list(self._subs.get(topic, [])):
            cb(topic, payload)

    async def handle_publish(
        self, topic: str, payload: str, username: Optional[str], password: Optional[str], qos: int = 1
    ) -> bool:
        await asyncio.sleep(self.simulate_latency_ms / 1000.0)
        if topic.startswith(DEFAULT_MQTT_TOPICS["cmd_prefix"]):
            # Requirement X: reject unauthorized clients
            if self.valid_users.get(username or "") != password:
                self.rejected_unauthorized += 1
                self._emit(
                    DEFAULT_MQTT_TOPICS["events"],
                    json.dumps({
                        "v": 1,
                        "type": "fault",
                        "code": "UNAUTHORIZED",
                        "device": "mqtt_broker",
                        "message": f"Rejected unauthorized MQTT command from user={username!r}",
                        "ts": int(time.time() * 1000),
                    }),
                )
                return True
            # Requirement X: reject malformed commands
            try:
                msg = json.loads(payload)
                if not isinstance(msg, dict) or not isinstance(msg.get("cmd_id"), int):
                    raise ValueError("missing integer cmd_id")
            except Exception as exc:
                self.rejected_malformed += 1
                self._emit(
                    DEFAULT_MQTT_TOPICS["reply"],
                    json.dumps({
                        "status": 400,
                        "ok": False,
                        "cmd_id": None,
                        "error": {"code": "MALFORMED", "message": str(exc)},
                    }),
                )
                return True

            cid = msg["cmd_id"]
            dup = cid in self._seen_cmd_ids
            self._seen_cmd_ids.add(cid)
            cmd_name = topic[len(DEFAULT_MQTT_TOPICS["cmd_prefix"]):]

            # Reply + completion emitted asynchronously (matches MqttBridge: mct431/reply + mct431/events)
            async def accept_and_complete_later() -> None:
                await asyncio.sleep(0.002)
                self._emit(
                    DEFAULT_MQTT_TOPICS["reply"],
                    json.dumps({
                        "status": 200,
                        "ok": True,
                        "cmd_id": cid,
                        "stage": "accepted",
                        "duplicate": dup,
                    }),
                )
                await asyncio.sleep(0.005)
                self._emit(
                    DEFAULT_MQTT_TOPICS["events"],
                    json.dumps({
                        "v": 1,
                        "type": "cmd_event",
                        "cmd_id": cid,
                        "cmd": cmd_name,
                        "stage": "completed",
                        "ts": int(time.time() * 1000),
                    }),
                )
                if cmd_name == "batch/start" and not dup:
                    await self._run_mock_batch(msg.get("target_parts", 5), msg.get("N", 5), msg.get("K", 2))

            asyncio.create_task(accept_and_complete_later())
            return True

        self._emit(topic, payload)
        return True

    async def _run_mock_batch(self, target: int, n: int, k: int) -> None:
        accepted = 0
        rejected = 0
        t0 = time.monotonic()
        for part_id in range(1, target + 1):
            await asyncio.sleep(0.005)
            verdict = "FAIL" if (part_id + k) % n == 0 else "PASS"
            if verdict == "PASS":
                accepted += 1
            else:
                rejected += 1
            self._emit(
                DEFAULT_MQTT_TOPICS["events"],
                json.dumps({
                    "v": 1,
                    "type": "part_event",
                    "part_id": part_id,
                    "job_id": 100 + part_id,
                    "stage": "completed",
                    "verdict": verdict,
                    "ts": int(time.time() * 1000),
                }),
            )
        dur_ms = int((time.monotonic() - t0) * 1000)
        self._emit(
            DEFAULT_MQTT_TOPICS["events"],
            json.dumps({
                "v": 1,
                "type": "batch_complete",
                "target": target,
                "produced": target,
                "inspected": target,
                "accepted": accepted,
                "rejected": rejected,
                "duration_ms": dur_ms,
                "ts": int(time.time() * 1000),
            }),
        )


class MockMqttAdapter:
    def __init__(self, broker: InMemoryMqttBroker, username: Optional[str] = None, password: Optional[str] = None) -> None:
        self.broker = broker
        self.username = username
        self.password = password
        self._cb: Optional[Callable[[str, str], None]] = None

    def set_on_message(self, callback: Callable[[str, str], None]) -> None:
        self._cb = callback

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def subscribe(self, topic: str, qos: int = 1) -> None:
        if self._cb is not None:
            self.broker.subscribe(topic, self._cb)

    async def publish(self, topic: str, payload: str, qos: int = 1) -> bool:
        return await self.broker.handle_publish(topic, payload, self.username, self.password, qos=qos)


async def start_mock_http_server() -> Tuple[web.AppRunner, int]:
    """Starts a minimal aiohttp Gateway mock implementing the v1 HTTP/WS contract."""
    ws_clients: set[web.WebSocketResponse] = set()
    seen_ids: set[int] = set()
    state = {"N": 5, "K": 2, "state": "idle"}

    async def broadcast(msg: Dict[str, Any]) -> None:
        text = json.dumps(msg, separators=(",", ":"))
        for ws in list(ws_clients):
            try:
                await ws.send_str(text)
            except Exception:
                ws_clients.discard(ws)

    async def run_batch(target: int, n: int, k: int) -> None:
        accepted = 0
        rejected = 0
        t0 = time.monotonic()
        for part_id in range(1, target + 1):
            await asyncio.sleep(0.005)
            verdict = "FAIL" if (part_id + k) % n == 0 else "PASS"
            if verdict == "PASS":
                accepted += 1
            else:
                rejected += 1
            await broadcast({
                "v": 1,
                "type": "part_event",
                "part_id": part_id,
                "job_id": 100 + part_id,
                "stage": "completed",
                "verdict": verdict,
                "ts": int(time.time() * 1000),
            })
        dur_ms = int((time.monotonic() - t0) * 1000)
        await broadcast({
            "v": 1,
            "type": "batch_complete",
            "target": target,
            "produced": target,
            "inspected": target,
            "accepted": accepted,
            "rejected": rejected,
            "duration_ms": dur_ms,
            "ts": int(time.time() * 1000),
        })

    async def handle_cmd(request: web.Request) -> web.Response:
        await asyncio.sleep(0.002)
        cmd_name = request.path.removeprefix("/api/v1/")
        body = await request.json()
        cid = body.get("cmd_id")
        if not isinstance(cid, int):
            return web.json_response(
                {"ok": False, "cmd_id": None, "error": {"code": "MALFORMED", "message": "cmd_id must be int"}},
                status=400,
            )
        dup = cid in seen_ids
        seen_ids.add(cid)

        async def finish() -> None:
            await asyncio.sleep(0.005)
            await broadcast({"v": 1, "type": "cmd_event", "cmd_id": cid, "cmd": cmd_name, "stage": "completed", "ts": int(time.time() * 1000)})
            if cmd_name == "batch/start" and not dup:
                await run_batch(body.get("target_parts", 5), state["N"], state["K"])

        if cmd_name == "config/inspection" and not dup:
            state["N"] = body.get("N", 5)
            state["K"] = body.get("K", 2)

        asyncio.create_task(finish())
        return web.json_response({"ok": True, "cmd_id": cid, "stage": "accepted", "duplicate": dup})

    async def handle_status(_request: web.Request) -> web.Response:
        return web.json_response({"v": 1, "type": "status", "state": state["state"], "mode": "production"})

    async def handle_ws(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        ws_clients.add(ws)
        await ws.send_str(json.dumps({"v": 1, "type": "status", "state": state["state"], "mode": "production"}))
        try:
            async for _ in ws:
                pass
        finally:
            ws_clients.discard(ws)
        return ws

    app = web.Application()
    for ep in ("batch/start", "batch/pause", "batch/resume", "batch/stop", "config/inspection", "mode", "fault/clear"):
        app.router.add_post(f"/api/v1/{ep}", handle_cmd)
    app.router.add_get("/api/v1/status", handle_status)
    app.router.add_get("/ws", handle_ws)

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port


# ======================================================================
# Metrics & Comparison Runner
# ======================================================================

def percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil((pct / 100.0) * len(s)) - 1))
    return s[idx]


def compute_jitter_ms(values: List[float]) -> float:
    if len(values) < 2:
        return 0.0
    diffs = [abs(values[i] - values[i - 1]) for i in range(1, len(values))]
    return statistics.mean(diffs)


async def run_trial(
    label: str,
    client: OperatorClient,
    target_parts: int,
    cycle_time_ms: int,
    inspect_time_ms: int,
    n: int,
    k: int,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    retries = 0
    dropped = 0
    batch_done = asyncio.get_running_loop().create_future()

    client.on("cmd_retry", lambda _e: None)

    def on_retry(_e: Any) -> None:
        nonlocal retries
        retries += 1

    def on_failed(_e: Any) -> None:
        nonlocal dropped
        dropped += 1

    def on_batch_complete(summary: Dict[str, Any]) -> None:
        if not batch_done.done():
            batch_done.set_result(summary)

    client.on("cmd_retry", on_retry)
    client.on("cmd_failed", on_failed)
    client.on("batch_complete", on_batch_complete)

    await client.connect()
    t_start = time.monotonic()

    # 1. Configure deterministic rule
    cfg_rec = await client.set_inspection_config(N=n, K=k)
    await asyncio.wait_for(cfg_rec.completed_future, timeout=5.0)

    # 2. Start batch
    start_rec = await client.start_batch(
        target_parts=target_parts,
        cycle_time_ms=cycle_time_ms,
        inspect_time_ms=inspect_time_ms,
    )
    await asyncio.wait_for(start_rec.accepted_future, timeout=5.0)

    # 3. Wait for batch completion
    summary_evt = await asyncio.wait_for(batch_done, timeout=max(10.0, target_parts * 2.0))
    elapsed_s = max(time.monotonic() - t_start, 1e-6)

    await client.disconnect()

    raw_rows: List[Dict[str, Any]] = []
    accept_rtts: List[float] = []
    for rec in client.commands.values():
        rtt = rec.accept_rtt_ms
        if rtt is not None:
            accept_rtts.append(rtt)
        raw_rows.append({
            "transport": label,
            "cmd_id": rec.cmd_id,
            "cmd": rec.cmd,
            "attempts": rec.attempts,
            "stage": rec.stage,
            "deliver_rtt_ms": f"{rec.deliver_rtt_ms:.3f}" if rec.deliver_rtt_ms is not None else "",
            "accept_rtt_ms": f"{rtt:.3f}" if rtt is not None else "",
            "complete_rtt_ms": f"{rec.complete_rtt_ms:.3f}" if rec.complete_rtt_ms is not None else "",
        })

    avg_lat = statistics.mean(accept_rtts) if accept_rtts else 0.0
    med_lat = statistics.median(accept_rtts) if accept_rtts else 0.0
    p95_lat = percentile(accept_rtts, 95.0)
    max_lat = max(accept_rtts) if accept_rtts else 0.0
    std_lat = statistics.stdev(accept_rtts) if len(accept_rtts) > 1 else 0.0
    jitter = compute_jitter_ms(accept_rtts)
    throughput_pps = summary_evt.get("inspected", target_parts) / elapsed_s
    total_cmds = len(client.commands)
    success_rate = ((total_cmds - dropped) / total_cmds * 100.0) if total_cmds else 0.0

    summary = {
        "run": 0,  # filled sequentially by caller
        "transport": label,
        "target_parts": target_parts,
        "cycle_time_ms": cycle_time_ms,
        "inspect_time_ms": inspect_time_ms,
        "inspected": summary_evt.get("inspected", 0),
        "accepted": summary_evt.get("accepted", 0),
        "rejected": summary_evt.get("rejected", 0),
        "avg_latency_ms": round(avg_lat, 3),
        "median_latency_ms": round(med_lat, 3),
        "p95_latency_ms": round(p95_lat, 3),
        "max_latency_ms": round(max_lat, 3),
        "std_latency_ms": round(std_lat, 3),
        "jitter_ms": round(jitter, 3),
        "throughput_pps": round(throughput_pps, 3),
        "delivery_success_pct": round(success_rate, 2),
        "retries": retries,
        "dropped": dropped,
        "elapsed_s": round(elapsed_s, 3),
        "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
    }
    return summary, raw_rows


def write_csv(path: str, rows: List[Dict[str, Any]]) -> None:
    if not rows:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Compare HTTP/WS vs MQTT under identical batch settings")
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--mqtt-qos", type=int, choices=[0, 1], default=1)
    parser.add_argument("--mqtt-user", default="operator")
    parser.add_argument("--mqtt-pass", default="secret")
    parser.add_argument("--target-parts", type=int, default=10)
    parser.add_argument("--cycle-time-ms", type=int, default=100)
    parser.add_argument("--inspect-time-ms", type=int, default=50)
    parser.add_argument("--rule-n", type=int, default=5)
    parser.add_argument("--rule-k", type=int, default=2)
    parser.add_argument("--out-dir", default=os.path.join(ROOT, "results"))
    args = parser.parse_args()

    summaries: List[Dict[str, Any]] = []
    all_raw: List[Dict[str, Any]] = []

    if args.mode == "mock":
        runner, http_port = await start_mock_http_server()
        broker = InMemoryMqttBroker(valid_users={args.mqtt_user: args.mqtt_pass})
        try:
            http_client = OperatorClient(host="127.0.0.1", port=http_port, transport="http")
            s_http, r_http = await run_trial(
                "HTTP/WS", http_client, args.target_parts, args.cycle_time_ms, args.inspect_time_ms, args.rule_n, args.rule_k
            )
            s_http["run"] = 1
            summaries.append(s_http)
            all_raw.extend(r_http)

            mqtt_adapter = MockMqttAdapter(broker, username=args.mqtt_user, password=args.mqtt_pass)
            mqtt_client = OperatorClient(transport="mqtt", mqtt_qos=args.mqtt_qos, mqtt_adapter=mqtt_adapter)
            s_mqtt, r_mqtt = await run_trial(
                f"MQTT (QoS {args.mqtt_qos})", mqtt_client, args.target_parts, args.cycle_time_ms, args.inspect_time_ms, args.rule_n, args.rule_k
            )
            s_mqtt["run"] = 2
            summaries.append(s_mqtt)
            all_raw.extend(r_mqtt)

            # Security check (Req X): unauthorized and malformed commands
            unauth_ok = await broker.handle_publish("mct431/cmd/batch/stop", '{"cmd_id":9999}', "intruder", "wrong")
            malformed_ok = await broker.handle_publish("mct431/cmd/batch/stop", '{not-json', args.mqtt_user, args.mqtt_pass)
            assert unauth_ok and broker.rejected_unauthorized == 1, "Unauthorized MQTT command was not rejected"
            assert malformed_ok and broker.rejected_malformed == 1, "Malformed MQTT command was not rejected"
            print(f"[Security OK] unauthorized_rejected={broker.rejected_unauthorized}, malformed_rejected={broker.rejected_malformed}")
        finally:
            await runner.cleanup()
    else:
        http_client = OperatorClient(host=args.host, port=args.http_port, transport="http")
        s_http, r_http = await run_trial(
            "HTTP/WS", http_client, args.target_parts, args.cycle_time_ms, args.inspect_time_ms, args.rule_n, args.rule_k
        )
        s_http["run"] = 1
        summaries.append(s_http)
        all_raw.extend(r_http)

        mqtt_client = OperatorClient(
            host=args.host,
            mqtt_host=args.host,
            mqtt_port=args.mqtt_port,
            mqtt_qos=args.mqtt_qos,
            mqtt_username=args.mqtt_user,
            mqtt_password=args.mqtt_pass,
            transport="mqtt",
        )
        s_mqtt, r_mqtt = await run_trial(
            f"MQTT (QoS {args.mqtt_qos})", mqtt_client, args.target_parts, args.cycle_time_ms, args.inspect_time_ms, args.rule_n, args.rule_k
        )
        s_mqtt["run"] = 2
        summaries.append(s_mqtt)
        all_raw.extend(r_mqtt)

    summary_path = os.path.join(args.out_dir, f"comparison_summary_{args.mode}.csv")
    raw_path = os.path.join(args.out_dir, f"comparison_raw_{args.mode}.csv")
    write_csv(summary_path, summaries)
    write_csv(raw_path, all_raw)

    print("\n=== Transport Comparison Summary ===")
    for s in summaries:
        print(json.dumps(s))
    print(f"\nSaved:\n  {summary_path}\n  {raw_path}")


if __name__ == "__main__":
    asyncio.run(main())

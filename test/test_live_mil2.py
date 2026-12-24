"""End-to-end LIVE test against Person 1's mil-2 Gateway + mock_boards + real MQTT broker.

Verifies:
  1. HTTP/WS OperatorClient talks to mil-2 gateway.py on port 8081.
  2. MQTT OperatorClient talks to mil-2 MqttBridge over TCP 1883 (user: operator).
  3. Runs real mil-2 benchmark mode (udp, tcp, mqtt_qos0, mqtt_qos1) via OperatorClient
     and captures live `benchmark_result` events emitted on BOTH WebSocket and mct431/events.
  4. Saves the summary CSV in Yousef's exact column format to results/comparison_summary_live.csv.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
import sys
import time
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

PORT = 8081                                                     # as in start.bat
PASSWORD = os.environ.get("OPERATOR_PASSWORD", "operator_pass")  # the broker password of the user "operator"

from operator_client import OperatorClient


async def main() -> None:
    base = int(time.time() * 1000) % 0xE0000000                 # new command IDs for every run
    http_client = OperatorClient(host="127.0.0.1", port=PORT, transport="http", timeout_ms=2000)
    mqtt_client = OperatorClient(
        host="127.0.0.1",
        port=PORT,
        transport="mqtt",
        timeout_ms=2000,
        mqtt_host="127.0.0.1",
        mqtt_port=1883,
        mqtt_qos=1,
        mqtt_username="operator",
        mqtt_password=PASSWORD,
    )

    ws_bench: List[Dict[str, Any]] = []
    mqtt_bench: List[Dict[str, Any]] = []
    mqtt_replies: List[Dict[str, Any]] = []

    http_client.on("benchmark_result", lambda m: ws_bench.append(m))
    mqtt_client.on("benchmark_result", lambda m: mqtt_bench.append(m))
    mqtt_client.on("cmd_accepted", lambda e: mqtt_replies.append(e))

    await http_client.connect()
    await mqtt_client.connect()
    await asyncio.sleep(0.3)

    # 1. Switch to benchmark mode over HTTP/WS
    rec_mode = await http_client.set_mode("benchmark", cmd_id=base + 1)
    mode_resp = await asyncio.wait_for(rec_mode.accepted_future, timeout=3.0)
    print("[HTTP/WS] set_mode(benchmark):", mode_resp)

    # 2. Verify MQTT operator command path (duplicate suppression check via mct431/cmd -> mct431/reply)
    rec_dup1 = await mqtt_client.set_mode("benchmark", cmd_id=base + 2)
    r1 = await asyncio.wait_for(rec_dup1.accepted_future, timeout=3.0)
    rec_dup2 = await mqtt_client.set_mode("benchmark", cmd_id=base + 2)
    r2 = await asyncio.wait_for(rec_dup2.accepted_future, timeout=3.0)
    print(f"[MQTT] same cmd_id: first duplicate={r1.get('duplicate')}, second duplicate={r2.get('duplicate')}")

    # 3. Trigger real mil-2 benchmark runs (small count=10, repetitions=1 so it finishes in ~15s)
    for idx, transport in enumerate(("udp", "tcp", "mqtt_qos0", "mqtt_qos1"), start=1):
        before = len(mqtt_bench)
        cid = base + 100 + idx
        rec = await mqtt_client.send_command(
            "/api/v1/benchmark/start",
            "benchmark/start",
            {"transport": transport, "count": 10, "repetitions": 1, "fault": "none"},
            cmd_id=cid,
        )
        ans = await asyncio.wait_for(rec.accepted_future, timeout=3.0)
        print(f"[MQTT] benchmark/start ({transport}): ok={ans.get('ok')}")

        # Wait for all 6 condition runs (3 payloads x 2 rates) for this transport
        deadline = time.monotonic() + 25.0
        while len(mqtt_bench) - before < 6 and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        print(f"  -> received {len(mqtt_bench) - before}/6 benchmark_result events on mct431/events")

    # 4. Return to production mode
    rec_back = await mqtt_client.set_mode("production", cmd_id=base + 999)
    await asyncio.wait_for(rec_back.accepted_future, timeout=3.0)

    await http_client.disconnect()
    await mqtt_client.disconnect()

    print(f"\nTotal benchmark_result received: WS={len(ws_bench)}, MQTT={len(mqtt_bench)}")

    # 5. Export summary CSV compatible with Yousef's plot_benchmarks.py / plot_benchmarks.m
    out_path = os.path.join(ROOT, "test", "results", "comparison_summary_live.csv")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    rows = []
    for i, m in enumerate(mqtt_bench, start=1):
        rows.append({
            "run": i,
            "transport": str(m.get("transport", "")).upper(),
            "payload_bytes": m.get("payload_bytes", ""),
            "requested_rate": m.get("requested_rate", ""),
            "achieved_rate": m.get("achieved_rate", ""),
            "avg_latency_ms": m.get("avg_latency_ms", ""),
            "median_latency_ms": m.get("median_latency_ms", ""),
            "p95_latency_ms": m.get("p95_latency_ms", ""),
            "max_latency_ms": m.get("max_latency_ms", ""),
            "jitter_ms": m.get("jitter_ms", ""),
            "goodput_bytes_s": m.get("goodput_bytes_s", ""),
            "throughput_pps": m.get("throughput_pps", ""),
            "success_pct": m.get("success_pct", ""),
            "retries": 0,
            "dropped": m.get("dropped", 0),
            "corrupted": m.get("corrupted", 0),
            "duplicates": m.get("duplicates", 0),
            "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime((m.get("ts") or time.time() * 1000) / 1000.0)),
        })
    if rows:
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"Saved live CSV: {out_path}")


if __name__ == "__main__":
    asyncio.run(main())

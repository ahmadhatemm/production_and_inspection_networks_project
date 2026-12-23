"""Unit tests for operator_client.py (Person 3 — HTTP/WS & MQTT adapters)."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from operator_client import DEFAULT_MQTT_TOPICS, OperatorClient
from compare_transports import InMemoryMqttBroker, MockMqttAdapter, start_mock_http_server


class TestOperatorClientMqtt(unittest.IsolatedAsyncioTestCase):
    async def test_3_stage_lifecycle_and_normalized_events(self):
        broker = InMemoryMqttBroker(valid_users={"op": "pw"}, simulate_latency_ms=1.0)
        client = OperatorClient(
            transport="mqtt",
            mqtt_adapter=MockMqttAdapter(broker, username="op", password="pw"),
        )
        seen = []
        for evt in ("cmd_created", "cmd_delivered", "cmd_accepted", "cmd_completed", "part_event", "batch_complete"):
            client.on(evt, lambda _d, name=evt: seen.append(name))

        batch_done = asyncio.get_running_loop().create_future()
        client.on("batch_complete", lambda d: batch_done.set_result(d) if not batch_done.done() else None)

        await client.connect()
        rec = await client.start_batch(target_parts=4, cycle_time_ms=50, inspect_time_ms=25, cmd_id=42)
        await asyncio.wait_for(rec.accepted_future, timeout=2.0)
        await asyncio.wait_for(rec.completed_future, timeout=2.0)
        summary = await asyncio.wait_for(batch_done, timeout=2.0)
        await client.disconnect()

        self.assertIn("cmd_created", seen)
        self.assertIn("cmd_delivered", seen)
        self.assertIn("cmd_accepted", seen)
        self.assertIn("cmd_completed", seen)
        self.assertIn("part_event", seen)
        self.assertEqual(summary["inspected"], 4)
        self.assertTrue(seen.index("cmd_delivered") < seen.index("cmd_accepted") < seen.index("cmd_completed"))

    async def test_duplicate_cmd_id_suppressed(self):
        broker = InMemoryMqttBroker(valid_users={"op": "pw"}, simulate_latency_ms=1.0)
        client = OperatorClient(
            transport="mqtt",
            mqtt_adapter=MockMqttAdapter(broker, username="op", password="pw"),
        )
        await client.connect()
        r1 = await client.pause_batch(cmd_id=77)
        await asyncio.wait_for(r1.accepted_future, timeout=2.0)
        await asyncio.wait_for(r1.completed_future, timeout=2.0)
        r2 = await client.pause_batch(cmd_id=77)
        d2 = await asyncio.wait_for(r2.accepted_future, timeout=2.0)
        await client.disconnect()

        self.assertFalse(r1.duplicate)
        self.assertTrue(d2["duplicate"])

    async def test_unauthorized_and_malformed_rejected(self):
        broker = InMemoryMqttBroker(valid_users={"op": "pw"}, simulate_latency_ms=1.0)
        client = OperatorClient(
            transport="mqtt",
            mqtt_adapter=MockMqttAdapter(broker, username="op", password="pw"),
        )
        faults = []
        client.on("fault", lambda d: faults.append(d))
        await client.connect()

        await broker.handle_publish(f"{DEFAULT_MQTT_TOPICS['cmd_prefix']}batch/stop", '{"cmd_id":1}', "bad", "creds")
        await broker.handle_publish(f"{DEFAULT_MQTT_TOPICS['cmd_prefix']}batch/stop", "{bad-json", "op", "pw")
        await client.disconnect()

        self.assertEqual(broker.rejected_unauthorized, 1)
        self.assertEqual(broker.rejected_malformed, 1)
        self.assertEqual(len(faults), 1)
        self.assertEqual(faults[0]["code"], "UNAUTHORIZED")

    async def test_retry_with_same_cmd_id_on_timeout(self):
        class SilentAdapter:
            def __init__(self):
                self.published = []

            def set_on_message(self, _cb):
                pass

            async def connect(self):
                pass

            async def disconnect(self):
                pass

            async def subscribe(self, _topic, qos=1):
                pass

            async def publish(self, _topic, payload, qos=1):
                self.published.append(json.loads(payload)["cmd_id"])
                return True

        adapter = SilentAdapter()
        client = OperatorClient(transport="mqtt", timeout_ms=50, max_retries=2, mqtt_adapter=adapter)
        failed = asyncio.get_running_loop().create_future()
        client.on("cmd_failed", lambda d: failed.set_result(d) if not failed.done() else None)

        await client.connect()
        rec = await client.pause_batch(cmd_id=55)
        await asyncio.wait_for(failed, timeout=2.0)
        # Retrieve expected rejection exceptions so asyncio stays warning-free
        with self.assertRaises(RuntimeError):
            await rec.accepted_future
        with self.assertRaises(RuntimeError):
            await rec.completed_future
        await client.disconnect()

        self.assertEqual(adapter.published, [55, 55, 55])

    async def test_benchmark_result_event_forwarded(self):
        broker = InMemoryMqttBroker(valid_users={"op": "pw"}, simulate_latency_ms=1.0)
        client = OperatorClient(
            transport="mqtt",
            mqtt_adapter=MockMqttAdapter(broker, username="op", password="pw"),
        )
        got = []
        client.on("benchmark_result", lambda d: got.append(d))
        await client.connect()
        await broker.handle_publish(
            DEFAULT_MQTT_TOPICS["events"],
            json.dumps({
                "v": 1,
                "type": "benchmark_result",
                "transport": "mqtt_qos1",
                "avg_latency_ms": 12.5,
                "throughput_pps": 10.0,
            }),
            "op",
            "pw",
        )
        await client.disconnect()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["transport"], "mqtt_qos1")


class TestOperatorClientHttp(unittest.IsolatedAsyncioTestCase):
    async def test_http_ws_lifecycle(self):
        runner, port = await start_mock_http_server()
        try:
            client = OperatorClient(host="127.0.0.1", port=port, transport="http")
            events = []
            for evt in ("cmd_delivered", "cmd_accepted", "cmd_completed", "batch_complete"):
                client.on(evt, lambda _d, name=evt: events.append(name))

            batch_done = asyncio.get_running_loop().create_future()
            client.on("batch_complete", lambda d: batch_done.set_result(d) if not batch_done.done() else None)

            await client.connect()
            rec = await client.start_batch(target_parts=3, cycle_time_ms=50, inspect_time_ms=25, cmd_id=11)
            await asyncio.wait_for(rec.accepted_future, timeout=2.0)
            await asyncio.wait_for(rec.completed_future, timeout=2.0)
            summary = await asyncio.wait_for(batch_done, timeout=2.0)
            await client.disconnect()

            self.assertEqual(summary["inspected"], 3)
            self.assertIn("cmd_delivered", events)
            self.assertIn("cmd_accepted", events)
            self.assertIn("cmd_completed", events)
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main()

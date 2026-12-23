"""Integration test: OperatorClient (Person 3) against the REAL Milestone 1 Gateway.

Imports `gw` directly from the cloned repo:
  D:\\Downloads\\networks milestone 2\\production_and_inspection_networks_project-main\\gateway

No ESP32 hardware is required — ESP32 A & B messages are injected straight into
`gw.engine` while `OperatorClient` talks to the real aiohttp HTTP + WebSocket server.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest

ABDALLAH_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M1_GATEWAY_DIR = os.path.abspath(
    os.path.join(ABDALLAH_DIR, "..", "production_and_inspection_networks_project-main", "gateway")
)
for p in (ABDALLAH_DIR, M1_GATEWAY_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from aiohttp import web

from gw import serialproto as sp
from gw.app import Gateway
from gw.config import Config
from gw.server import build_app
from operator_client import OperatorClient


class TestAgainstRealM1Gateway(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        cfg = Config(http_host="127.0.0.1", http_port=0, b_port=0, status_period_ms=200)
        self.gw = Gateway(cfg, serial_port=None, log_dir=None, console=False)

        # Capture outbound frames/messages sent by the real engine
        self.a_out = []
        self.b_out = []
        self.gw.serial.write = lambda frame: (self.a_out.append(frame) or True)
        self.gw.bserver.send = lambda body: (self.b_out.append(json.loads(body)) or True)

        app = build_app(self.gw)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.a_seq = 0

    async def asyncTearDown(self):
        await self.runner.cleanup()
        self.gw.evidence.close()

    def _connect_fake_stations(self):
        now = self.gw.now()
        self.gw.engine.on_a_frame(sp.atr_build(0, self.a_seq, sp.prod_encode(sp.ProdMsg(sp.PM_HEARTBEAT, 0))), now)
        self.a_seq += 1
        self.gw.engine.on_b_message(json.dumps({"type": "HELLO", "device": "esp32_b", "fw": "1.0.0"}).encode(), now)
        self.gw.engine.on_b_message(json.dumps({"type": "HEARTBEAT", "seq": 0}).encode(), now)

    async def test_config_duplicate_and_status_over_real_http_ws(self):
        self._connect_fake_stations()
        client = OperatorClient(host="127.0.0.1", port=self.port, transport="http", timeout_ms=1000)

        statuses = []
        delivered = []
        accepted = []
        completed = []
        client.on("status", lambda s: statuses.append(s))
        client.on("cmd_delivered", lambda e: delivered.append(e))
        client.on("cmd_accepted", lambda e: accepted.append(e))
        client.on("cmd_completed", lambda e: completed.append(e))

        await client.connect()
        # Real WS sends an immediate status snapshot on connect
        await asyncio.sleep(0.05)
        self.assertGreaterEqual(len(statuses), 1)
        self.assertEqual(statuses[0]["state"], "idle")

        # Send config/inspection (cmd_id=101)
        rec = await client.set_inspection_config(N=5, K=2, cmd_id=101)
        data = await asyncio.wait_for(rec.accepted_future, timeout=2.0)
        self.assertTrue(data["ok"])
        self.assertFalse(data.get("duplicate", False))

        # Simulate ESP32 B confirming CONFIG so real gateway emits cmd_event completed on WS
        cfg_msg = [m for m in self.b_out if m.get("type") == "CONFIG"][-1]
        now = self.gw.now()
        self.gw.engine.on_b_message(
            json.dumps({"type": "ACK", "ref": "CONFIG", "cmd_id": cfg_msg["cmd_id"], "status": "accepted"}).encode(), now
        )
        self.gw.engine.on_b_message(
            json.dumps({
                "type": "CONFIG_DONE",
                "cmd_id": cfg_msg["cmd_id"],
                "N": cfg_msg["N"],
                "K": cfg_msg["K"],
                "inspect_time_ms": cfg_msg["inspect_time_ms"],
            }).encode(),
            now,
        )
        await asyncio.wait_for(rec.completed_future, timeout=2.0)

        # Send exact same cmd_id=101 again -> real gateway must suppress duplicate
        dup_rec = await client.set_inspection_config(N=5, K=2, cmd_id=101)
        dup_data = await asyncio.wait_for(dup_rec.accepted_future, timeout=2.0)
        self.assertTrue(dup_data["ok"])
        self.assertTrue(dup_data["duplicate"])

        # Verify GET /api/v1/status reflects N=5, K=2
        st = await client.get_status()
        self.assertEqual(st["params"]["N"], 5)
        self.assertEqual(st["params"]["K"], 2)

        await client.disconnect()

        self.assertGreaterEqual(len(delivered), 2)
        self.assertGreaterEqual(len(accepted), 2)
        self.assertGreaterEqual(len(completed), 1)

    async def test_invalid_state_rejected_409_by_real_gateway(self):
        self._connect_fake_stations()
        client = OperatorClient(host="127.0.0.1", port=self.port, transport="http", timeout_ms=1000)
        rejected = []
        client.on("cmd_rejected", lambda e: rejected.append(e))

        await client.connect()
        # Start before config/inspection -> real gateway returns 409 INVALID_STATE
        rec = await client.start_batch(target_parts=5, cycle_time_ms=100, inspect_time_ms=50, cmd_id=202)
        with self.assertRaises(RuntimeError) as ctx:
            await asyncio.wait_for(rec.accepted_future, timeout=2.0)
        # Retrieve completed_future exception so asyncio emits no warning
        with self.assertRaises(RuntimeError):
            await rec.completed_future
        await client.disconnect()

        self.assertIn("INVALID_STATE", str(ctx.exception))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["status"], 409)


if __name__ == "__main__":
    unittest.main()

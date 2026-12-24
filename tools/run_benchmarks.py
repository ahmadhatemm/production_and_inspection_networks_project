#!/usr/bin/env python3
"""Runs the test matrix through a running gateway and collects the CSV files in results/.

    python tools/run_benchmarks.py                                     everything: normal operation, then the four faults
    python tools/run_benchmarks.py --faults none                       normal operation only (about 55 minutes)
    python tools/run_benchmarks.py --transport udp --count 20 --repetitions 1 --out trial      a quick trial

Run it on the gateway PC, from the repository folder, while start.bat is running and no batch is active.
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import random
import shutil
import sys

import aiohttp

LOGS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gateway", "logs", "benchmark")
FAULTS = ["none", "omit", "duplicate", "corrupt", "disconnect"]


async def command(http: aiohttp.ClientSession, api: str, name: str, body: dict) -> int:
    cmd_id = random.randrange(1, 0xE0000000)
    async with http.post(f"{api}/api/v1/{name}", json={"cmd_id": cmd_id, **body}) as r:
        answer = await r.json()
    if r.status != 200:
        raise SystemExit(f"{name} refused ({r.status}): {answer['error']['message']}")
    return cmd_id


async def run_fault(http: aiohttp.ClientSession, ws, args, fault: str) -> bool:
    cmd_id = await command(http, args.gateway, "benchmark/start", {
        "transport": args.transport, "fault": fault, "count": args.count, "repetitions": args.repetitions})
    print(f"\n=== {args.transport}, fault={fault} (cmd_id={cmd_id})", flush=True)
    async for frame in ws:
        if frame.type != aiohttp.WSMsgType.TEXT:
            continue
        m = json.loads(frame.data)
        if m["type"] == "benchmark_result":
            print(f"{m['transport']:10} {m['payload_bytes']:>4} B {m['requested_rate']:>3}/s run {m['repetition']}: "
                  f"RTT {m['avg_latency_ms']} ms, success {m['success_pct']} %, dropped {m['dropped']}, "
                  f"duplicates {m['duplicates']}, recovery {m['recovery_s']} s", flush=True)
        elif m["type"] == "cmd_event" and m["cmd_id"] == cmd_id and m["stage"] in ("completed", "failed"):
            print(f"--- {m['stage']} {m.get('reason', '')}", flush=True)
            return m["stage"] == "completed"
    raise SystemExit("the gateway closed the WebSocket: is it still running?")


async def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--gateway", default="http://127.0.0.1:8081")
    p.add_argument("--transport", default="all")
    p.add_argument("--faults", nargs="+", default=FAULTS, choices=FAULTS)
    p.add_argument("--count", type=int, default=500)
    p.add_argument("--repetitions", type=int, default=3)
    p.add_argument("--out", default="results")
    args = p.parse_args()

    before = set(glob.glob(os.path.join(LOGS, "*.csv")))
    ok = True
    try:
        async with aiohttp.ClientSession() as http, http.ws_connect(f"{args.gateway}/ws") as ws:
            await command(http, args.gateway, "mode", {"mode": "benchmark"})
            for fault in args.faults:
                ok &= await run_fault(http, ws, args, fault)
            await command(http, args.gateway, "mode", {"mode": "production"})
    finally:                                        # keep what was measured even if a run was cut short
        os.makedirs(args.out, exist_ok=True)
        for path in sorted(set(glob.glob(os.path.join(LOGS, "*.csv"))) - before):
            shutil.copy(path, args.out)
            print("saved", os.path.join(args.out, os.path.basename(path)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

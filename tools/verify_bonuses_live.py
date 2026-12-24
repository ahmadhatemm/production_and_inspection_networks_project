#!/usr/bin/env python3
"""Live end-to-end hardware verification of Bonuses 1-4 against physical ESP32 B.

Verifies on real ESP32 B hardware (connected on COM3 for serial log capture only;
OTA is performed 100% wirelessly over Wi-Fi):
  1. Bonus 3: End-to-End AES-256-GCM encryption on LAN TCP :5000 + CONFIG round-trip
  2. Bonus 1: Deep Sleep trigger (sensor fault), power-saving sleep, timer wake-up & safe reconnect
  3. Bonus 2: Cross-network Cloud Relay failover (MQTTS TLS :8883 + AES-256-GCM) when LAN TCP :5000 is blocked
  4. Bonus 4: Wireless OTA firmware update (v1.0.0 -> v1.1.0 across app0 -> app1) with SHA-256 verification

Usage:
    python tools/verify_bonuses_live.py --com COM3 --gw-ip 10.152.171.63 --ota-bin .arduino_build/esp32b_v1.1.0.bin
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import serial

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SerialMonitor:
    def __init__(self, port: str, baud: int = 115200) -> None:
        self.port = port
        self.baud = baud
        self.lines: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ser: serial.Serial | None = None

    def start(self) -> None:
        self._ser = serial.Serial()
        self._ser.port = self.port
        self._ser.baudrate = self.baud
        self._ser.timeout = 0.2
        self._ser.dtr = False
        self._ser.rts = False
        self._ser.open()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set() and self._ser is not None:
            try:
                raw = self._ser.readline()
                if raw:
                    line = raw.decode("utf-8", "replace").rstrip()
                    if line:
                        self.lines.append(line)
                        print(f"  [ESP32-SERIAL] {line}", flush=True)
            except Exception:
                break

    def reset_board(self) -> None:
        if self._ser is None:
            return
        self._ser.rts = True
        time.sleep(0.1)
        self._ser.rts = False

    def wait_for_text(self, needle: str, timeout: float = 20.0, start_idx: int = 0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for line in self.lines[start_idx:]:
                if needle in line:
                    return True
            time.sleep(0.2)
        return False

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass


def http_json(method: str, url: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def wait_status(base_url: str, pred, timeout: float = 25.0, desc: str = "") -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        try:
            code, data = http_json("GET", f"{base_url}/api/v1/ota/status")
            if code == 200:
                last = data
                if pred(data):
                    return data
        except Exception:
            pass
        time.sleep(0.5)
    raise AssertionError(f"Timeout waiting for {desc}; last status={last}")


def start_gateway(http_port: int, b_port: int, ota_bin: str, use_relay: bool = True) -> subprocess.Popen:
    cmd = [
        sys.executable,
        os.path.join(ROOT, "gateway", "gateway.py"),
        "--http-port", str(http_port),
        "--b-port", str(b_port),
        "--encrypt",
    ]
    if use_relay:
        cmd += ["--relay-broker", "broker.hivemq.com", "--relay-port", "8883"]
    if ota_bin:
        cmd += ["--ota-bin", ota_bin]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    # Wait for HTTP port to answer
    base = f"http://127.0.0.1:{http_port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            code, _ = http_json("GET", f"{base}/api/v1/ota/status")
            if code == 200:
                return proc
        except Exception:
            time.sleep(0.25)
    proc.terminate()
    raise RuntimeError("Gateway failed to start")


def stop_gateway(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--com", default="COM3")
    p.add_argument("--gw-ip", required=True)
    p.add_argument("--ota-bin", required=True)
    p.add_argument("--http-port", type=int, default=8080)
    args = p.parse_args()

    mon = SerialMonitor(args.com)
    mon.start()
    gw: subprocess.Popen | None = None
    base = f"http://127.0.0.1:{args.http_port}"

    try:
        # =====================================================================
        # TEST 1: Bonus 3 (AES-256-GCM Encrypted LAN TCP :5000) + CONFIG
        # =====================================================================
        print("\n=== TEST 1: Bonus 3 (AES-256-GCM Encryption on LAN TCP :5000) ===")
        gw = start_gateway(args.http_port, b_port=5000, ota_bin=args.ota_bin, use_relay=True)
        mon.reset_board()
        st = wait_status(base, lambda s: s.get("connected") and s.get("fw") == "1.0.0", timeout=25, desc="ESP32 B v1.0.0 connect")
        print(f"  Gateway status: {st}")
        assert st["encrypted"] is True, "Expected encrypted=True"

        code, cfg_resp = http_json("POST", f"{base}/api/v1/config/inspection", {"cmd_id": 101, "N": 5, "K": 2})
        print(f"  CONFIG over encrypted link: HTTP {code} -> {cfg_resp}")
        assert code == 200 and cfg_resp.get("ok") is True
        print("  [PASS] Bonus 3 verified (AES-256-GCM encrypted link + live CONFIG)!")

        # =====================================================================
        # TEST 2: Bonus 1 (Deep Sleep on Sensor Fault + Safe Timer Wake-Up)
        # =====================================================================
        print("\n=== TEST 2: Bonus 1 (Deep Sleep + Timer Wake-Up & Safe Resume) ===")
        idx = len(mon.lines)
        code, slp = http_json("POST", f"{base}/api/v1/esp32b/sleep", {"reason": "sensor_fault", "sleep_s": 6})
        print(f"  Triggered Deep Sleep: HTTP {code} -> {slp}")
        assert code == 200 and slp.get("ok") is True
        assert mon.wait_for_text("Entering Deep Sleep for 6 s", timeout=8, start_idx=idx), "Did not see Deep Sleep entry"
        assert mon.wait_for_text("Wake #1 from Deep Sleep", timeout=18, start_idx=idx), "Did not see Wake #1 after Deep Sleep"
        st2 = wait_status(base, lambda s: s.get("connected") and s.get("fw") == "1.0.0", timeout=25, desc="ESP32 B reconnect after Deep Sleep")
        print(f"  Reconnected after Deep Sleep: {st2}")
        code, cfg2 = http_json("POST", f"{base}/api/v1/config/inspection", {"cmd_id": 102, "N": 3, "K": 1})
        assert code == 200 and cfg2.get("ok") is True
        print("  [PASS] Bonus 1 verified (Deep Sleep -> Timer Wake #1 -> Reconnected -> CONFIG OK)!")

        # =====================================================================
        # TEST 3: Bonus 2 (Isolated Networks: Cloud Relay MQTTS TLS + AES-256-GCM)
        # =====================================================================
        print("\n=== TEST 3: Bonus 2 (Cross-Network Cloud Relay over MQTTS TLS :8883) ===")
        stop_gateway(gw)
        gw = None
        # Restart gateway with TCP on port 5099 so ESP32 B's LAN TCP :5000 is unreachable (simulates Hotspot A vs Hotspot B)
        gw = start_gateway(args.http_port, b_port=5099, ota_bin=args.ota_bin, use_relay=True)
        idx = len(mon.lines)
        mon.reset_board()
        assert mon.wait_for_text("Active transport: Cloud Relay MQTTS TLS", timeout=30, start_idx=idx), "ESP32 B did not switch to Cloud Relay"
        st3 = wait_status(base, lambda s: s.get("connected") and s.get("transport") == "relay", timeout=25, desc="ESP32 B on Cloud Relay")
        print(f"  Gateway status via Cloud Relay: {st3}")
        assert st3["encrypted"] is True and st3["relay_connected"] is True
        code, cfg3 = http_json("POST", f"{base}/api/v1/config/inspection", {"cmd_id": 103, "N": 4, "K": 1})
        print(f"  CONFIG over Cloud Relay (MQTTS TLS + AES-256-GCM): HTTP {code} -> {cfg3}")
        assert code == 200 and cfg3.get("ok") is True
        print("  [PASS] Bonus 2 verified (Cross-network MQTTS TLS + AES-256-GCM Cloud Relay)!")

        # =====================================================================
        # TEST 4: Bonus 4 (Wireless OTA Update: v1.0.0 app0 -> v1.1.0 app1)
        # =====================================================================
        print("\n=== TEST 4: Bonus 4 (Wireless OTA Firmware Update v1.0.0 -> v1.1.0) ===")
        # Restart Gateway on normal TCP :5000 so OTA download + post-OTA connect are fast
        stop_gateway(gw)
        gw = start_gateway(args.http_port, b_port=5000, ota_bin=args.ota_bin, use_relay=True)
        mon.reset_board()
        wait_status(base, lambda s: s.get("connected") and s.get("fw") == "1.0.0", timeout=25, desc="ESP32 B v1.0.0 ready for OTA")

        idx = len(mon.lines)
        ota_url = f"http://{args.gw_ip}:{args.http_port}/ota/firmware.bin"
        code, ota_resp = http_json("POST", f"{base}/api/v1/ota/update", {"url": ota_url, "version": "1.1.0"})
        print(f"  Triggered Wireless OTA: HTTP {code} -> {ota_resp}")
        assert code == 200 and ota_resp.get("ok") is True

        assert mon.wait_for_text("status=rebooting version=1.1.0", timeout=60, start_idx=idx), "OTA did not finish flashing"
        assert mon.wait_for_text('Running fw=1.1.0 from partition "app1"', timeout=25, start_idx=idx), "ESP32 B did not boot v1.1.0 from app1"
        st4 = wait_status(base, lambda s: s.get("connected") and s.get("fw") == "1.1.0", timeout=25, desc="ESP32 B v1.1.0 online")
        print(f"  Post-OTA Gateway status: {st4}")
        assert mon.wait_for_text("Firmware 1.1.0 verified healthy (rollback cancelled)", timeout=15, start_idx=idx), "Rollback cancel not confirmed"
        print("  [PASS] Bonus 4 verified (Wireless OTA flashed app1, rebooted into fw=1.1.0, cancelled rollback)!")

        print("\n============================================================")
        print("ALL 4 BONUSES PASSED 100% ON PHYSICAL ESP32 B HARDWARE!")
        print("============================================================")
        return 0
    finally:
        if gw is not None:
            stop_gateway(gw)
        mon.stop()


if __name__ == "__main__":
    raise SystemExit(main())

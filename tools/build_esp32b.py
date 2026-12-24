#!/usr/bin/env python3
"""Build (and optionally USB-flash) ESP32_B using Arduino-ESP32 (ESP-IDF v5.5 libs).

Compiles the exact ESP32_B/main/*.c files with a dual-OTA partition table
(PartitionScheme=min_spiffs: 2 x 1.9 MB OTA slots + rollback) so you can build
both initial USB firmware and wireless OTA .bin updates on Windows without needing
a separate ESP-IDF installation.

Usage:
    python tools/build_esp32b.py --fw-version 1.0.0 --flash COM3
    python tools/build_esp32b.py --fw-version 1.1.0 --out .arduino_build/esp32b_v1.1.0.bin
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_DIR = os.path.join(ROOT, "ESP32_B", "main")
BUILD_ROOT = os.path.join(ROOT, ".arduino_build")

# Exact source list matching ESP32_B/main/CMakeLists.txt
C_SOURCES = [
    "main.c",
    "bench_echo.c",
    "bench_net.c",
    "bench_mqtt.c",
    "bonus_crypto.c",
    "bonus_ota.c",
    "bonus_relay.c",
    "bonus_sleep.c",
    "link.c",
    "station.c",
]

INO_SHIM = """// Auto-generated Arduino shim calling ESP32_B/main/main.c directly.
extern "C" {
void esp32b_init(void);
void esp32b_loop_once(void);
}

void setup() {
    esp32b_init();
}

void loop() {
    esp32b_loop_once();
}
"""


def find_arduino_cli() -> str:
    env_cli = shutil.which("arduino-cli")
    if env_cli:
        return env_cli
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe"),
        r"C:\Program Files\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise SystemExit("arduino-cli not found. Install Arduino IDE or ESP-IDF.")


def main() -> int:
    p = argparse.ArgumentParser(description="Build & flash ESP32_B with dual-OTA partition table")
    p.add_argument("--fw-version", default="1.0.0", help="FW_VERSION string baked into firmware")
    p.add_argument("--relay-force", action="store_true", help="Force Cloud Relay (Bonus 2) even on LAN")
    p.add_argument("--idle-ms", type=int, default=90000, help="SLEEP_IDLE_MS override")
    p.add_argument("--flash", metavar="PORT", default="", help="USB COM port to flash (e.g. COM3)")
    p.add_argument("--out", metavar="BIN", default="", help="Copy compiled app .bin here (for wireless OTA)")
    args = p.parse_args()

    cli = find_arduino_cli()
    sketch_dir = os.path.join(BUILD_ROOT, "esp32b_sketch")
    out_dir = os.path.join(BUILD_ROOT, f"out_{args.fw_version}")
    if os.path.isdir(sketch_dir):
        shutil.rmtree(sketch_dir)
    os.makedirs(sketch_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    # Copy headers and selected C sources from ESP32_B/main/
    for fname in os.listdir(MAIN_DIR):
        src = os.path.join(MAIN_DIR, fname)
        if not os.path.isfile(src):
            continue
        if fname.endswith(".h") or fname in C_SOURCES:
            shutil.copy2(src, os.path.join(sketch_dir, fname))

    with open(os.path.join(sketch_dir, "esp32b_sketch.ino"), "w", encoding="utf-8") as f:
        f.write(INO_SHIM)

    overrides = [
        f'#define FW_VERSION "{args.fw_version}"',
        f"#define SLEEP_IDLE_MS {args.idle_ms}",
    ]
    if args.relay_force:
        overrides.append("#define BONUS_RELAY_FORCE 1")
    with open(os.path.join(sketch_dir, "build_overrides.h"), "w", encoding="utf-8") as f:
        f.write("\n".join(overrides) + "\n")

    fqbn = "esp32:esp32:esp32:PartitionScheme=min_spiffs,UploadSpeed=921600"
    extra_c = "-DARDUINO=10812 -DESP_PLATFORM"

    cmd = [
        cli, "compile",
        "--fqbn", fqbn,
        "--build-property", f"compiler.c.extra_flags={extra_c}",
        "--output-dir", out_dir,
        sketch_dir,
    ]
    print(f"Building ESP32_B fw={args.fw_version} (dual-OTA min_spiffs)...")
    res = subprocess.run(cmd)
    if res.returncode != 0:
        return res.returncode

    app_bin = os.path.join(out_dir, "esp32b_sketch.ino.bin")
    if not os.path.isfile(app_bin):
        raise SystemExit(f"Expected binary not found: {app_bin}")

    with open(app_bin, "rb") as f:
        data = f.read()
    sha = hashlib.sha256(data).hexdigest()
    print(f"Built {app_bin} ({len(data)} bytes, sha256={sha})")

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        shutil.copy2(app_bin, args.out)
        print(f"Copied OTA binary to {args.out}")

    if args.flash:
        up_cmd = [
            cli, "upload",
            "--fqbn", fqbn,
            "--port", args.flash,
            "--input-dir", out_dir,
        ]
        print(f"Flashing {args.flash}...")
        res = subprocess.run(up_cmd)
        return res.returncode

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# MCT 431 — Bonuses 1–4 Implementation & TA Demo Guide (`feature/bonuses`)

All four embedded/network bonuses are implemented across **ESP32 B** (`ESP32_B/`) and the **Python Gateway** (`gateway/`) while preserving 100% backward compatibility with Milestone 1 & Milestone 2.

---

## 1. Summary of Bonuses

| # | Bonus | ESP32 B Files | Gateway Files | How It Works |
|---|---|---|---|---|
| **1** | **Idle / Deep Sleep Mode** | `ESP32_B/main/bonus_sleep.c`, `bonus_sleep.h` | `gateway/gw/engine.py`, `server.py` | Automatically enters `esp_deep_sleep` with RTC timer wake-up on (a) prolonged network drop (`SLEEP_NET_DROP_MS=40s`), (b) prolonged inactivity (`SLEEP_IDLE_MS=90s`), or (c) sensor fault (physical `BOOT`/GPIO0 held 1.5s or `POST /api/v1/esp32b/sleep`). Tracks wake cycles in `RTC_DATA_ATTR` and cleanly reconnects & resumes once cleared. |
| **2** | **Two Isolated Networks (Hotspot A ↔ Hotspot B)** | `ESP32_B/main/bonus_relay.c`, `bonus_relay.h`, `link.c` | `gateway/gw/cloud_relay.py`, `app.py` | Both ESP32 B (on Hotspot A) and the Gateway (on Hotspot B) connect outbound over **MQTTS TLS (`broker.hivemq.com:8883`)** on a private session channel (`mct431/relay/<channel>/{b2gw,gw2b}`). If LAN TCP `:5000` is unreachable after 2 tries, ESP32 B automatically fails over to Cloud Relay with zero router configuration. |
| **3** | **End-to-End Payload Encryption** | `ESP32_B/main/bonus_crypto.c`, `bonus_crypto.h`, `link.c` | `gateway/gw/crypto.py`, `links.py`, `cloud_relay.py` | Every message on TCP `:5000` and Cloud Relay is encrypted end-to-end with **AES-256-GCM** (`0xAE 0x51` magic/AAD + 12-byte hardware TRNG nonce + ciphertext + 16-byte GCM auth tag). Plaintext or tampered packets are immediately rejected. Cloud Relay adds **TLS 1.2** on top of AES-256-GCM. |
| **4** | **Wireless OTA Firmware Updates** | `ESP32_B/main/bonus_ota.c`, `bonus_ota.h`, `partitions.csv`, `sdkconfig.defaults` | `gateway/gw/server.py`, `app.py` | Dual-OTA partition table (`app0`/`ota_0` + `app1`/`ota_1`, 1.9 MB each) with rollback protection (`esp_ota_mark_app_valid_cancel_rollback`). Gateway hosts the `.bin` at `/ota/firmware.bin` and triggers wireless flashing via `POST /api/v1/ota/update` with SHA-256 verification. |

---

## 2. Building & Flashing ESP32 B

1. Copy `ESP32_B/main/secrets.example.h` to `ESP32_B/main/secrets.h` (gitignored) and set `WIFI_SSID`, `WIFI_PASSWORD`, and `GATEWAY_IP`.
2. **Option A — Windows with Arduino IDE / `arduino-cli` (used & verified on hardware):**
   ```powershell
   # Initial USB flash (only needed once to install the dual-OTA partition table):
   python tools/build_esp32b.py --fw-version 1.0.0 --flash COM3

   # Build a new firmware binary for wireless OTA (no USB cable needed):
   python tools/build_esp32b.py --fw-version 1.1.0 --out .arduino_build/esp32b_v1.1.0.bin
   ```
3. **Option B — Native ESP-IDF (`idf.py`):**
   ```powershell
   cd ESP32_B
   idf.py fullclean
   idf.py build flash monitor
   ```
   `ESP32_B/partitions.csv` and `ESP32_B/sdkconfig.defaults` configure the dual-OTA table, rollback protection, and full root CA bundle automatically.

---

## 3. Running the Gateway with Bonuses Enabled

```powershell
python gateway/gateway.py `
  --http-port 8080 `
  --encrypt `
  --relay-broker broker.hivemq.com `
  --relay-port 8883 `
  --ota-bin .arduino_build/esp32b_v1.1.0.bin `
  --ui-dir src/static
```

* **Check live bonus status:** `GET http://127.0.0.1:8080/api/v1/ota/status`
* **Trigger Wireless OTA (Bonus 4):**
  ```powershell
  Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/v1/ota/update `
    -ContentType "application/json" `
    -Body '{"url":"http://<GATEWAY_IP>:8080/ota/firmware.bin","version":"1.1.0"}'
  ```
* **Trigger Deep Sleep / Sensor Fault (Bonus 1):**
  Hold the ESP32 B **BOOT** button (`GPIO0`) for 1.5 s, disconnect the Gateway for 40 s, leave idle for 90 s, or call:
  ```powershell
  Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/v1/esp32b/sleep `
    -ContentType "application/json" `
    -Body '{"reason":"sensor_fault","sleep_s":8}'
  ```
* **Verify End-to-End Encryption (Bonus 3):**
  Capture TCP port `5000` in Wireshark while `--encrypt` is active — payloads begin with `AE 51` followed by opaque random ciphertext; zero JSON text appears on the wire.
* **Verify Isolated Networks (Bonus 2):**
  Connect ESP32 B to **Hotspot A** and the Gateway laptop to **Hotspot B** (both with internet access). ESP32 B automatically fails over to `mqtts://broker.hivemq.com:8883` and `GET /api/v1/ota/status` reports `"transport":"relay","encrypted":true,"relay_connected":true`.

---

## 4. Automated Live Verification Script

```powershell
python tools/verify_bonuses_live.py --com COM3 --gw-ip <GATEWAY_IP> --ota-bin .arduino_build/esp32b_v1.1.0.bin
```

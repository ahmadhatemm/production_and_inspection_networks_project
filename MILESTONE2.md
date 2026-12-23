# Milestone 2: benchmark mode and MQTT

## The idea in one minute

The gateway sends a test record (ATR) to an ESP32 and starts a timer. The ESP32 checks the record and sends the same bytes back. The gateway stops the timer, checks the bytes and counts the result. This is repeated 500 times per run, over six protocols. **Only the way the bytes travel changes, so the comparison is fair.**

```
gateway                                             ESP32
bench.py  -> bench_links.py -> serial / TCP / UDP -> bench_echo.c checks CRC and payload
(timer)   <- (one class per <- / MQTT / Modbus    <- sends the same bytes back
             protocol)                               (bad record: no answer)
```

| File | What it does |
| --- | --- |
| `gateway/gw/bench.py` | Sends at a fixed rate, checks answers, calculates results, writes CSV |
| `gateway/gw/bench_links.py` | One class per protocol, all with `open`, `close`, `send`, `recv` |
| `gateway/gw/mqtt_bridge.py` | Operator commands and status over MQTT |
| `gateway/mosquitto/` | Broker settings: `mosquitto.conf`, and `acl` (who may use which topic) |
| `ESP32_A/main/station.c` | Serial echo (records with `test_id` other than 0) |
| `ESP32_B/main/bench_echo.c` | Checks a record |
| `ESP32_B/main/bench_net.c` | TCP, UDP and Modbus TCP servers |
| `ESP32_B/main/bench_mqtt.c` | MQTT client |

The production link of ESP32 B is still the custom TCP one. The team can keep it or change it after seeing the results, but must justify the choice with its own data.

## Setup (once)

1. `cd gateway`, then `python -m pip install -r requirements.txt`.
2. Install Mosquitto. If it installed itself as a Windows service, stop that first, because it uses the same port: `net stop mosquitto` (as administrator).
3. Create the three broker users. In `gateway/mosquitto`, choose your own passwords:

   ```
   mosquitto_passwd -c passwd gateway
   mosquitto_passwd passwd operator
   mosquitto_passwd passwd esp32b
   ```

4. In `ESP32_B/main/secrets.h`, set `MQTT_PASSWORD` to the `esp32b` password.
5. Allow port 1883 through the Windows firewall (as you did for 5000).
6. Build and flash both boards. The first ESP32 B build needs internet, because it downloads the MQTT library.

## Run

```
cd gateway\mosquitto
mosquitto -c mosquitto.conf -v
```

In a second terminal (PowerShell):

```
cd gateway
$env:MQTT_PASSWORD = "the gateway password"
python gateway.py --serial COM10 --mqtt 127.0.0.1 --ui-dir ..\src\static
```

Start a benchmark (third terminal). Use a new `cmd_id` each time:

```
$api = "http://localhost:8080/api/v1"
Invoke-RestMethod -Method Post "$api/mode" -Body '{"cmd_id":101,"mode":"benchmark"}'
Invoke-RestMethod -Method Post "$api/benchmark/start" -Body '{"cmd_id":102,"transport":"udp"}'
```

| Field | Values | If left out |
| --- | --- | --- |
| `transport` | `serial`, `tcp`, `udp`, `mqtt_qos0`, `mqtt_qos1`, `modbus`, `all` | required |
| `fault` | `none`, `omit`, `duplicate`, `corrupt`, `disconnect` | `none` |
| `count` | records per run | 500 |
| `repetitions` | runs per condition | 3 |

Each start covers payloads 16, 64, 128 and rates 10 and 50. With the defaults, one protocol takes about 9 minutes and `all` about 55. `benchmark/stop` ends it early and keeps the finished runs. Set the mode back to `production` before starting a batch.

**Without boards:** `python tests/mock_boards.py ESP32B_PASSWORD`, then start the gateway with the command at the top of that file.

## Results

Two CSV files in `gateway/logs/benchmark/`: `..._summary.csv` (one row per run) and `..._raw.csv` (every round-trip time). The dashboard receives each summary row live as this message, on the WebSocket and on MQTT:

```json
{"v":1,"type":"benchmark_result","ts":1798038660907,
 "test_id":4334,"transport":"udp","repetition":1,"payload_bytes":64,"requested_rate":50,"fault":"none","count":500,
 "achieved_rate":49.98,"avg_latency_ms":6.1,"median_latency_ms":5.8,"p95_latency_ms":9.4,"max_latency_ms":21.0,
 "stdev_ms":1.9,"jitter_ms":1.4,"goodput_bytes_s":3198.0,"throughput_pps":49.97,"success_pct":100.0,
 "missing":0,"corrupted":0,"duplicates":0,"out_of_order":0,"late":0,"recovery_s":null}
```

(The numbers are only an example.) A value that could not be measured is `null`.

| Name | Meaning |
| --- | --- |
| latency | Round-trip time, measured only on the gateway's clock |
| `jitter_ms` | Average change between one round-trip time and the next |
| `goodput_bytes_s` | Correct payload bytes per second: no headers, no duplicates |
| `success_pct` | Correct answers within 1 second, divided by `count` |
| `late` | Correct, but slower than 1 second |
| `corrupted` | Answers that arrived damaged. A damaged *request* gets no answer, so it is `missing` |
| `recovery_s` | From cutting the link to the first correct answer. Includes the 2 s the link is kept down |

There is no `retries` field: the benchmark never re-sends, because that would hide losses.

## Fault tests

| Fault | What the gateway does | Expected for 500 records |
| --- | --- | --- |
| `omit` | Skips every 10th record | 50 missing |
| `duplicate` | Sends every 10th record twice | 50 duplicates, 100 % success |
| `corrupt` | Changes one byte after the CRC was calculated | 50 missing, because the ESP32 refuses them |
| `disconnect` | Closes the link for 2 s in the middle | `recovery_s` a little over 2 |

Unauthorised MQTT command: `python tests/unauthorized_mqtt.py ESP32B_PASSWORD`. Both attempts must say "Not authorized". The refused login is also written to `gateway/mosquitto/mosquitto.log`.

## MQTT topics

| Topic | Direction | Content |
| --- | --- | --- |
| `mct431/cmd/<command>` | operator to gateway | Same JSON as HTTP, e.g. `mct431/cmd/batch/start` |
| `mct431/reply` | gateway to operator | Answer to a command: `status` (200, 400, 409...) and the HTTP body |
| `mct431/status` | gateway to operator | `status` message, at least every second |
| `mct431/events` | gateway to operator | `cmd_event`, `part_event`, `fault`, `benchmark_result`, ... |
| `mct431/bench/req` | gateway to ESP32 B | Test record |
| `mct431/bench/resp` | ESP32 B to gateway | The echo, with the same QoS as the request |

Broker ports: 1883, and 9001 for web browsers (MQTT over WebSocket).

## Modbus TCP register map

ESP32 B is the server (port 502). The gateway writes with function 0x10 and reads with function 0x03.

| Register | Name | Written by |
| --- | --- | --- |
| 0 | `request_id`, new for each request | gateway |
| 1 | record length in bytes | gateway |
| 2 to 70 | record | gateway |
| 100 | `done_id` | ESP32 B |
| 101 | echo length in bytes | ESP32 B |
| 102 to 170 | echo | ESP32 B |

The gateway writes the request, then reads from 100 until `done_id` equals its `request_id`. So a successful write is never taken as completion, and an old answer is never accepted.

## Questions you may be asked

- **Why is the timer only on the gateway?** The two devices' clocks are not synchronised, so subtracting them would give a meaningless number.
- **Why does TCP need a length prefix and UDP not?** TCP is a stream of bytes with no message borders. A UDP datagram keeps its borders. Serial is also a stream, so it uses SLIP.
- **Why is Modbus slower?** Every record needs a write and at least one read: two round trips instead of one.
- **Why is MQTT slower than TCP?** Every message goes through the broker, in both directions.
- **What is timed for QoS 1?** The answer from ESP32 B's program, not the broker's acknowledgement (PUBACK).
- **Is the CRC security?** No. It finds accidental damage. Security here is the broker's passwords and topic permissions.
- **Why can serial be slow with 128 bytes?** 148 bytes at 115200 baud take about 13 ms in each direction, before any processing.
- **Why does the serial benchmark show ESP32 A as disconnected?** Only one program part can use the COM port, so production lets go of it until the benchmark ends.

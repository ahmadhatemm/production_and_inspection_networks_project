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

## Architecture

```mermaid
flowchart LR
  OP["Operator PC<br/>dashboard"] -- "HTTP commands, WebSocket status (8081)" --> GW
  OP -- "MQTT over WebSocket (9001), login" --> BR["Mosquitto broker<br/>passwords + topic permissions"]
  BR <-- "MQTT 1883" --> GW["Gateway PC<br/>engine, queue, benchmark"]
  A["ESP32 A<br/>production"] <-- "USB serial, SLIP + ATR" --> GW
  B["ESP32 B<br/>inspection"] <-- "production link: TCP 5000, length prefix + JSON" --> GW
  GW -- "benchmark: TCP 6001, UDP 6002, Modbus TCP 502" --> B
  B <-- "benchmark: MQTT 1883" --> BR
```

## States

```mermaid
stateDiagram-v2
  [*] --> Idle
  Idle --> Running: batch/start (rule set, both boards connected)
  Running --> Paused: batch/pause
  Paused --> Running: batch/resume
  Running --> Idle: batch/stop, or all parts produced and inspected
  Paused --> Idle: batch/stop
  Running --> Fault: board lost, stale result, retries used up
  Paused --> Fault: board lost, stale result, retries used up
  Fault --> Idle: fault/clear
```

Benchmark mode can only be selected in Idle, and a batch cannot start while it is selected.

## Setup (once per PC)

1. `cd gateway`, then `python -m pip install -r requirements.txt`.
2. Install Mosquitto, then double-click **`setup_once.bat`** and accept the administrator question. It stops the Mosquitto Windows service (it would block our own broker) and opens ports 5000, 8081, 1883 and 9001 in the firewall for the local network only.
3. Create the three broker users. In `gateway/mosquitto`, with passwords you choose:

   ```
   mosquitto_passwd -c passwd gateway
   mosquitto_passwd passwd operator
   mosquitto_passwd passwd esp32b
   ```

4. Write the `gateway` password, and nothing else, in `gateway/mosquitto/gateway_password.txt`.
5. Copy `ESP32_B/main/secrets.example.h` to `secrets.h` and fill in the Wi-Fi, this PC's IP address (`ipconfig`) and the `esp32b` password.
6. Build and flash both boards. The first ESP32 B build needs internet, because it downloads the MQTT and JSON libraries.

Git ignores the files with passwords (`secrets.h`, `passwd`, `gateway_password.txt`).

## Run

Double-click **`start.bat`**. It starts the broker, the gateway and the dashboard (`http://localhost:8081`). If ESP32 A is not on COM10, change the port at the top of the file.

On the dashboard's **Benchmark** page choose the protocol, fault, messages and repeats, then press **Start**. ESP32 A cannot make parts until the benchmark has finished. **Start** on the Production page switches back to production mode by itself.

**`demo.bat`** does the same as `start.bat` with two simulated boards, to work on the dashboard without hardware. Its times are not measurements.

**`check.bat`** tests both boards and all six protocols in about a minute. Close the gateway window first.

`python tools/run_benchmarks.py` runs the whole matrix and all fault tests one after another (about 4.7 hours) and collects the CSV files in `results/`. Add `--faults none` for normal operation only.

The same start over HTTP is `POST /api/v1/benchmark/start` with these fields and a new `cmd_id`:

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
 "dropped":0,"corrupted":0,"duplicates":0,"out_of_order":0,"late":0,"recovery_s":null,"modbus_transactions":null}
```

(The numbers are only an example.) A value that could not be measured is `null`.

| Name | Meaning |
| --- | --- |
| latency | Round-trip time, measured only on the gateway's clock |
| `jitter_ms` | Average change between one round-trip time and the next |
| `goodput_bytes_s` | Correct payload bytes per second: no headers, no duplicates |
| `success_pct` | Correct answers within 1 second, divided by `count` |
| `late` | Correct, but slower than 1 second |
| `corrupted` | Answers that arrived damaged. A damaged *request* gets no answer, so it is `dropped` |
| `recovery_s` | From cutting the link to the first correct answer. Includes the 2 s the link is kept down |
| `modbus_transactions` | Modbus only: register writes plus reads. At least 2 per record |

There is no `retries` field: the benchmark never re-sends, because that would hide losses.

## Fault tests

| Fault | What the gateway does | Expected for 500 records |
| --- | --- | --- |
| `omit` | Skips every 10th record | 50 dropped |
| `duplicate` | Sends every 10th record twice | 50 duplicates, 100 % success |
| `corrupt` | Changes one byte after the CRC was calculated | 50 dropped, because the ESP32 refuses them |
| `disconnect` | Closes the link for 2 s in the middle and sends nothing meanwhile | `recovery_s` a little over 2. Subtract 2 to get the real reconnect time |

Unauthorised MQTT command: `python tests/unauthorized_mqtt.py ESP32B_PASSWORD`. Both attempts must say "Not authorized". The refused login is also written to `gateway/mosquitto/mosquitto.log`.

In the `disconnect` test the outage is left out of the rate and throughput columns, and no record is dropped, because none was sent while the link was down. So look at `recovery_s` (in the CSV file), not at the dropped count.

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
| 101 | echo length in bytes, 0 = record refused | ESP32 B |
| 102 to 170 | echo | ESP32 B |

The gateway writes the request, then reads from 100 until `done_id` equals its `request_id`. So a successful write is never taken as completion, and an old answer is never accepted.

## Production link of ESP32 B

The production link is the custom TCP one from Milestone 1, which the project description allows if the benchmark supports it.

| Requirement | How the TCP link meets it |
| --- | --- |
| Job identifiers | `job_id` and `part_id` in `JOB_REQ`, repeated unchanged in `JOB_RESULT` |
| Acknowledgement | `ACK` accepted or rejected, 500 ms timeout, at most 4 tries with the same bytes |
| Completion is not transport success | Delivery (bytes written), acceptance (`ACK`) and completion (`JOB_RESULT` with PASS or FAIL) are separate events |
| Stale data | A result older than `inspect_time_ms` + 3000 ms, or for another job, is refused and raises the `STALE_RESULT` fault |
| Duplicates | ESP32 B remembers the last 32 `job_id` values and repeats the stored result instead of inspecting again |

Test of 24 December 2026 (500 records, 3 repetitions per condition, home Wi-Fi, benchmark firmware of the team version by Karam): over all conditions TCP averaged 20 ms round trip and answered everything. Modbus TCP averaged 23 ms, UDP 32 ms, MQTT QoS 1 43 ms and QoS 0 63 ms. All data and plots are in `results/`.

## Questions you may be asked

- **Why is the timer only on the gateway?** The two devices' clocks are not synchronised, so subtracting them would give a meaningless number.
- **Why does TCP need a length prefix and UDP not?** TCP is a stream of bytes with no message borders. A UDP datagram keeps its borders. Serial is also a stream, so it uses SLIP.
- **Why is Modbus slower?** Every record needs a write and at least one read: two round trips instead of one.
- **Why is MQTT slower than TCP?** Every message goes through the broker, in both directions.
- **What is timed for QoS 1?** The answer from ESP32 B's program, not the broker's acknowledgement (PUBACK).
- **Is the CRC security?** No. It finds accidental damage. Security here is the broker's passwords and topic permissions.
- **Why can serial be slow with 128 bytes?** 148 bytes at 115200 baud take about 13 ms in each direction, before any processing.
- **Why does the serial benchmark show ESP32 A as disconnected?** Only one program part can use the COM port, so production lets go of it until the benchmark ends.

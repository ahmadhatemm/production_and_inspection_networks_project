# Study guide

Read this first, with the code open next to it. About 1 hour.

## 1. The whole project in five sentences

1. **ESP32 A** pretends to make parts and tells the gateway about each one over the USB cable.
2. The **gateway** (Python, on the PC) puts each part in a queue of 5.
3. It sends the parts one by one over Wi-Fi to **ESP32 B**, which decides PASS or FAIL.
4. The **dashboard** (web page) sends commands to the gateway and shows what happens.
5. In **benchmark mode** the gateway instead sends test records to the boards over six protocols and measures which is best.

```
 dashboard  <-- HTTP + WebSocket, or MQTT -->  gateway  <-- USB serial (SLIP) -->  ESP32 A (makes parts)
                                                        <-- Wi-Fi TCP (JSON) -->   ESP32 B (inspects parts)
```

## 2. Follow one part (the most important thing to know)

Open `gateway/gw/engine.py`. The comment at the top lists the same steps.

| # | What happens | Where |
| --- | --- | --- |
| 1 | A sends `PART part_id=8` | `ESP32_A/main/station.c` |
| 2 | Gateway puts it in the queue and answers ACCEPTED. If the queue is full it answers QUEUE_FULL, and A offers the same part again every 200 ms | `engine.py`: `_on_part` |
| 3 | B is free, so the gateway sends `JOB_REQ job_id=28 part_id=8` | `engine.py`: `_dispatch` |
| 4 | B answers `ACK accepted` and starts its inspection timer | `ESP32_B/main/station.c`: `on_job_req` |
| 5 | Time is up. B calculates `(8 + K) mod N`. If it is 0 the part fails | `station.c`: `station_tick`, `station_verdict_fail` |
| 6 | B sends `JOB_RESULT job_id=28 verdict=FAIL` | `station.c`: `send_result` |
| 7 | Gateway counts it, answers ACK, and sends the next part | `engine.py`: `_on_job_result` |
| 8 | When all parts are inspected, the batch is complete | `engine.py`: `_check_complete` |

You can see exactly these messages in `gateway/logs/`.

## 3. The five ideas behind everything

**IDs.** Every command has a `cmd_id` and every job a `job_id`. They never change on the way, so an answer can always be matched to its question.

**Three separate events.** *Delivered*: the bytes were sent. *Accepted*: the receiver understood and agreed. *Completed*: the work is done. Example: a JOB_REQ that was delivered is not yet an inspected part.

**Retry.** No answer within 500 ms: send the same bytes again, at most 4 times in all. Then it is a fault. (`_send_request` and `tick`)

**Duplicates.** A retry can arrive twice, so the receiver remembers IDs. The second time it repeats its answer but does not do the work again.

**Heartbeats.** Every device says "I am alive" once a second. After 3 seconds of silence it counts as lost, and the gateway goes to the safe state, **Fault**: production stops and the queue is emptied, until the operator clears it.

## 4. The four states

```
          Start               Pause
  IDLE ----------> RUNNING ----------> PAUSED
   ^  <----------     |    <----------   |
   |   Stop, or       |      Resume      |
   |   all parts done |                  |
   |                  v                  v
   +---- Clear ---- FAULT <--------------+
                    (a device is lost, no answer, or a wrong or late result)
```

## 5. Reading order

| File | Lines | What to look for |
| --- | --- | --- |
| `ESP32_B/main/station.c` | 380 | `on_config`, `on_job_req`, `station_tick` |
| `ESP32_B/main/link.c` | 130 | Length + message over TCP |
| `ESP32_A/main/station.c` | 330 | Making parts, and waiting when the queue is full |
| `gateway/gw/engine.py` | 710 | Follow section 2 above, not top to bottom |
| `gateway/gw/bench.py` | 180 | `run_one`: send, receive, calculate |
| `gateway/gw/bench_links.py` | 220 | One class per protocol. Compare `UdpLink` (easiest) with `ModbusLink` |
| `ESP32_B/main/bench_net.c` | 230 | The other end of TCP, UDP and Modbus |
| `gateway/gw/mqtt_bridge.py` | 70 | MQTT topics to commands |

You only need to know what these do, not every line: `app.py` (connects everything), `server.py` (HTTP and WebSocket), `links.py` (COM port and TCP server), `serialproto.py` (SLIP, CRC), `config.py` (all numbers).

## 6. Why each link looks different

| Link | How the receiver knows where a message ends |
| --- | --- |
| USB serial | SLIP: a special byte (0xC0) before and after each message |
| TCP | 4 bytes with the length in front, because TCP is a stream |
| UDP | Nothing needed: one datagram is one message |
| MQTT | Nothing needed: the broker delivers whole messages |
| Modbus TCP | Its own header contains the length |

## 7. Live demo

1. Double-click `start.bat`. Wait until the page says "Ready for a batch".
2. Fill in the sentence under **Next batch** with the examiner's numbers: parts, times, K and N.
3. Press **Start**. The dashboard sends the rule to ESP32 B first, then starts the batch. To change the rule while paused, press **Send only the rule**.
4. Queue full: use cycle time 200, inspect time 1000.
5. Fault: unplug a board during a batch, plug it in again, **Clear Fault**.
6. Benchmark: open the **Benchmark** page, choose a protocol, 20 messages, 1 repeat, **Start**.
7. MQTT: on the **Log** page choose **MQTT, with a password**, type the `operator` password and press **Connect**. Everything still works.
8. The **Log** page shows when each command was delivered, accepted and completed.

More questions and answers, the topics, the Modbus registers and the result format are in `MILESTONE2.md`.

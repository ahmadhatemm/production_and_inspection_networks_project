# Milestone 2 ESP firmware notes

> Older notes. The ESP32 B benchmark, topics and register map listed below as missing now exist: see `MILESTONE2.md`.

## Added in this working copy

ESP32 A now has a USB/SLIP ATR benchmark echo path in `ESP32_A/main/station.c`. Production remains selected by `test_id == 0`. A non-zero `test_id` is treated as a benchmark record only when:

- ATR/CRC is valid;
- payload length is 16, 64, or 128 bytes;
- every byte matches `(seq + index) mod 256`.

A valid record is returned byte-for-byte in a new SLIP frame. Invalid CRC records are dropped by the existing ATR parser; invalid payload pattern/size is counted as a benchmark error. This supports the USB Serial benchmark endpoint.

## Still required for a complete Milestone 2 ESP implementation

The current Milestone 1 repo does not define the finalized benchmark message envelope or transport-selection protocol. The task split assigns that JSON schema to the Gateway owner. The ESP32 B production firmware currently handles HELLO, HEARTBEAT, CONFIG, JOB_REQ and ACK over TCP, but has no benchmark ATR endpoint. TCP/UDP/MQTT QoS 0/1/Modbus TCP benchmark adapters on ESP32 B must use the exact same agreed ATR record and response semantics. In particular, MQTT and Modbus need topic/register definitions, component dependencies, and agreed connection roles.

Do not flash/use a multi-transport implementation until the Gateway owner publishes those details. Otherwise Gateway and ESP can compile while remaining wire-incompatible. This working copy intentionally does not invent MQTT topics or a Modbus register map.

## Next integration contract to freeze

- Which board receives network benchmark traffic (ESP32 B is the existing Wi-Fi station).
- How ATR bytes are represented in TCP/UDP/MQTT and how the gateway selects a transport.
- MQTT broker address, topic names, QoS handling, client authentication and request/response correlation.
- Modbus TCP server/client role, unit ID, register map, byte order and sequence/completion handshake.
- Fault injection controls for omitted, duplicated and corrupted-after-CRC records, plus reconnect test procedure.

## Build status

This is an ESP-IDF source change based on the uploaded Milestone 1 repository. It has not been built or tested on hardware in this session. Update the ESP32 A host-side expectations for non-zero `test_id` as part of the team's test/integration work.

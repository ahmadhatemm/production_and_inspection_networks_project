# Milestone 2 ESP benchmark prototype

ESP32 A already has a USB/SLIP ATR echo path in `main/station.c`: nonzero `test_id`, payload sizes 16/64/128, CRC-16/CCITT-FALSE, and bytes `seq + index` are validated before an exact-record echo.

ESP32 B now includes `main/bench_echo.c` / `.h`, a matching raw ATR validation and echo helper. It is compiled into the ESP-IDF component. This first cut is a callable helper only: the existing TCP link still carries length-prefixed JSON and does not dispatch ATR benchmark records yet. The Gateway team must agree how a network transport carries/selects ATR bytes before wiring the handler into the live TCP/UDP/MQTT/Modbus paths.

This is an integration starting point for the team, not a hardware-verified release. Flash and stress trials still need the boards and Gateway; record overflow, heartbeat timing and benchmark CSV evidence during those runs.

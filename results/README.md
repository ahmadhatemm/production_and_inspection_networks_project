# Benchmark results (measured on the real boards)

Measured on 24 December 2026 with both ESP32 boards. Wi-Fi: a home router (gateway PC and ESP32 B on the same network). ESP32 A was on a USB cable.

**Software version:** these numbers come from the team version prepared by Karam (his firmware and gateway), not from the merged code in this repository. The benchmark method, the test record and the ESP32 B benchmark servers are the same.

| Files | Test | Settings |
| --- | --- | --- |
| `normal_*.csv` | Normal operation | 6 protocols, 16/64/128 bytes, 10 and 50 messages/s, 500 messages, 3 repetitions (108 runs) |
| `fault_omit_*.csv`, `fault_duplicate_*.csv`, `fault_corrupt_*.csv`, `fault_disconnect_*.csv` | Controlled faults | the same conditions, but 100 messages and 1 repetition (36 runs each) |
| `plots/` | Plots, and all numbers in `tables.md` | |

`_raw.csv` has one row per message, `_summary.csv` one row per run. `MILESTONE2.md` explains the columns. The column `missing` here is called `dropped` in the merged code.

## Reading the numbers

- The Wi-Fi had slow moments and the protocols were tested one after another. A small difference between two Wi-Fi protocols can come from the network. For example, MQTT QoS 0 looks slower than QoS 1 here, which the protocol itself does not explain.
- UDP duplicates also appear in normal operation. The gateway sent every record once, so the extra copies came from the network.
- Modbus TCP needs at least two transactions per message, so it did not always reach 50 messages/s.
- In the disconnect test the link is closed for 2 s on purpose. `recovery_s` includes those 2 s.

## Not measurements

`tools/sample_benchmark.csv` is example data, and `test/results/*.csv` were made with simulated boards. Do not use them in the report.

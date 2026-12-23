# Person 3 — MQTT Client & Automated Tests (Milestone 2)

Drop-in files aligned with the `mil-2` branch (`mct431/*` topics, HTTP/WS `8080`, MQTT TCP `1883`, MQTT WS `9001`, `paho-mqtt>=2.0`).

## Contents

- `src/static/operator_client.js` — Dual-transport browser client (`http` / `mqtt`) preserving all Milestone 1 events plus `benchmark_result`.
- `src/static/mqtt.min.js` — Browser MQTT-over-WebSocket library (add `<script src="mqtt.min.js"></script>` right before `operator_client.js` in `src/static/index.html`).
- `src/operator_client.py` — Dual-transport Python client (`aiohttp` + `paho-mqtt>=2.0`).
- `test/compare_transports.py` — Automated HTTP/WS vs. MQTT comparison harness (`--mode mock` / `--mode live`), exporting CSVs compatible with Yousef's `plot_benchmarks.py` and `plot_benchmarks.m`.
- `test/test_operator_client.py` — Unit tests for MQTT & HTTP/WS lifecycle, duplicate suppression, retries, unauthorized/malformed rejection, and `benchmark_result`.
- `test/test_m1_gateway_integration.py` — Integration tests against the real Gateway HTTP/WS server.
- `test/test_live_mil2.py` — Live end-to-end test against `mil-2` `gateway.py` + `mock_boards.py` + broker.
- `test/results/comparison_summary_mock.csv` & `comparison_summary_live.csv` — Verified sample outputs.

## Run Tests

```powershell
python -m unittest test/test_operator_client.py -v
python test/compare_transports.py --mode mock --target-parts 10
```

> Note: Passwords and `__pycache__` are excluded. Set real broker credentials when running live tests against Mosquitto.

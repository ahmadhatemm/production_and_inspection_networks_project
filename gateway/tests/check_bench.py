"""Short hardware check of benchmark mode: sends 20 test records per protocol straight to the boards.

    python tests/check_bench.py COM10 192.168.1.50                      serial, TCP, UDP, Modbus
    python tests/check_bench.py COM10 192.168.1.50 GATEWAY_PASSWORD     also MQTT (Mosquitto must be running)

COM10 is ESP32 A's port. 192.168.1.50 is ESP32 B's address: its serial monitor shows it as "board IP".
Run it from the gateway folder. Close the gateway and ESP32 A's serial monitor first.
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gw.bench import run_one
from gw.bench_links import ModbusLink, MqttLink, SerialLink, TcpLink, UdpLink

if len(sys.argv) < 3:
    sys.exit(__doc__)
com_port, b_ip = sys.argv[1], sys.argv[2]
links = {
    "ESP32 A serial": SerialLink(com_port, 115200),
    "ESP32 B TCP": TcpLink(b_ip, 6001),
    "ESP32 B UDP": UdpLink(b_ip, 6002),
    "ESP32 B Modbus": ModbusLink(b_ip, 502),
}
if len(sys.argv) > 3:
    for qos in (0, 1):
        links[f"ESP32 B MQTT QoS {qos}"] = MqttLink("127.0.0.1", 1883, "gateway", sys.argv[3], qos)

failed = 0
for test_id, (name, link) in enumerate(links.items(), start=1):
    try:
        link.open()
        r, _ = run_one(link, test_id, size=64, rate=10, count=20, fault="none", stop=threading.Event())
        link.close()
        ok = r["success_pct"] == 100
        text = f"{r['success_pct']:.0f} % answered, average {r['avg_latency_ms']} ms"
    except Exception as e:
        ok, text = False, str(e)
    failed += not ok
    print("PASS " if ok else "FAIL ", f"{name:20}", text)

print("\nALL PASSED" if failed == 0 else f"\n{failed} FAILED")
sys.exit(1 if failed else 0)

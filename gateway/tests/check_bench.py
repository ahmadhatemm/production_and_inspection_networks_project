"""Short hardware check of benchmark mode: sends 20 test records per protocol to the real boards.

    python tests/check_bench.py COM10        (COM10 is ESP32 A's port; check.bat runs this for you)

Close the gateway first. MQTT is tested if the environment variable MQTT_PASSWORD holds the "gateway" password.
"""
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gw.bench import run_one
from gw.bench_links import ModbusLink, MqttLink, SerialLink, TcpLink, UdpLink


def find_esp32_b() -> str:
    """ESP32 B always tries to connect to the gateway's port 5000. Take that connection's address."""
    print("waiting for ESP32 B to connect ...")
    with socket.create_server(("0.0.0.0", 5000)) as server:
        server.settimeout(30)
        connection, address = server.accept()
        connection.close()
        return address[0]


if len(sys.argv) < 2:
    sys.exit(__doc__)
password = os.environ.get("MQTT_PASSWORD")
try:
    b_ip = find_esp32_b()
except TimeoutError:
    sys.exit("FAIL  ESP32 B did not connect. Is it on, on the same Wi-Fi, and is GATEWAY_IP in secrets.h this PC's address?")
print("ESP32 B is at", b_ip)

links = {
    "ESP32 A serial": SerialLink(sys.argv[1], 115200),
    "ESP32 B TCP": TcpLink(b_ip, 6001),
    "ESP32 B UDP": UdpLink(b_ip, 6002),
    "ESP32 B Modbus": ModbusLink(b_ip, 502),
}
if password:
    links["ESP32 B MQTT QoS 0"] = MqttLink("127.0.0.1", 1883, "gateway", password, 0)
    links["ESP32 B MQTT QoS 1"] = MqttLink("127.0.0.1", 1883, "gateway", password, 1)
    time.sleep(5)                                   # the broker may have just started: let ESP32 B log in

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

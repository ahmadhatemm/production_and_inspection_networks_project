"""Stand-in for the benchmark side of both ESP32 boards, to try benchmark mode without hardware.

    python tests/mock_boards.py                     serial, TCP, UDP and Modbus
    python tests/mock_boards.py MQTT_PASSWORD       also MQTT, with the password of the broker user "esp32b"

Then start the gateway with:
    python gateway.py --serial socket://127.0.0.1:7000 --mqtt 127.0.0.1 --set bench_b_ip=127.0.0.1 --set bench_modbus_port=5020
"""
import os
import socket
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gw import serialproto as sp
from gw.bench import make_payload
from gw.bench_links import TOPIC_REQ, TOPIC_RESP
from gw.bproto import FrameDecoder, frame_encode


def echo(record: bytes):
    """The same rule as bench_echo.c: return a good record unchanged, and nothing for a bad one."""
    try:
        test_id, seq, payload = sp.atr_parse(record)
    except sp.AtrError:
        return None
    return record if test_id != 0 and payload == make_payload(seq, len(payload)) else None


def tcp_server(port: int, handle) -> None:
    """Calls handle(connection) for each client, one at a time."""
    with socket.create_server(("0.0.0.0", port)) as server:
        while True:
            conn, _ = server.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with conn:
                try:
                    handle(conn)
                except OSError:
                    pass


def framed(make_decoder, encode):
    """A handler for a byte stream (serial or TCP): cut out the records and echo each one."""
    def handle(conn) -> None:
        decoder = make_decoder()
        while data := conn.recv(4096):
            for record in decoder.feed(data):
                if echo(record):
                    conn.sendall(encode(record))
    return handle


def modbus(conn) -> None:
    response = bytes(4)                             # registers 100...: done_id, length, record
    while request := conn.recv(4096):               # good enough here: one request arrives in one piece
        pdu = request[7:]
        if pdu[0] == 0x10:                          # write: registers 0... = request_id, length, record
            request_id, length = struct.unpack(">HH", pdu[6:10])
            response = pdu[6:] if echo(pdu[10:10 + length]) else pdu[6:8] + bytes(2)     # length 0 = refused
            reply = pdu[:5]
        else:                                       # read
            size = 2 * struct.unpack(">H", pdu[3:5])[0]
            reply = bytes([0x03, size]) + response[:size].ljust(size, b"\0")
        conn.sendall(request[:4] + struct.pack(">HB", len(reply) + 1, 1) + reply)


def udp(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("0.0.0.0", port))
        while True:
            try:
                record, sender = s.recvfrom(2048)
            except ConnectionResetError:            # Windows: the gateway closed its socket before an echo arrived
                continue
            if echo(record):
                s.sendto(record, sender)


def mqtt(password: str) -> None:
    import paho.mqtt.client as paho
    client = paho.Client(paho.CallbackAPIVersion.VERSION2)
    client.username_pw_set("esp32b", password)
    client.on_connect = lambda c, u, flags, reason, props: (print("MQTT:", reason), c.subscribe(TOPIC_REQ, qos=1))
    client.on_message = lambda c, u, m: echo(m.payload) and c.publish(TOPIC_RESP, m.payload, qos=m.qos)
    client.connect("127.0.0.1", 1883)
    client.loop_start()


if __name__ == "__main__":
    serial_handler = framed(lambda: sp.SlipDecoder(sp.ATR_MAX_FRAME_LEN), sp.slip_encode)
    tcp_handler = framed(FrameDecoder, frame_encode)
    for target, args in ((tcp_server, (7000, serial_handler)), (tcp_server, (6001, tcp_handler)),
                         (tcp_server, (5020, modbus)), (udp, (6002,))):
        threading.Thread(target=target, args=args, daemon=True).start()
    if len(sys.argv) > 1:
        mqtt(sys.argv[1])
    print("mock boards are running, Ctrl+C to stop")
    while True:
        time.sleep(1)

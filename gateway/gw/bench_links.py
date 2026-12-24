"""Benchmark mode: one small class per protocol. They all carry the same test record (ATR) to an ESP32 and back.

Every class has the same four methods, so bench.py can use any of them without knowing which one it is:
    open()            connect
    close()           disconnect
    send(record)      send one record
    recv(timeout)     return one received record, or None if nothing came within timeout seconds
"""
from __future__ import annotations

import queue
import select
import socket
import struct
import threading
import time

from . import serialproto as sp
from .bproto import FrameDecoder, frame_encode

try:
    import serial                                   # pyserial
except ImportError:
    serial = None
try:
    import paho.mqtt.client as mqtt                 # paho-mqtt
except ImportError:
    mqtt = None

CONNECT_TIMEOUT_S = 3.0
MODBUS_TIMEOUT_S = 1.0                              # give up on one Modbus request after this long

TOPIC_REQ = "mct431/bench/req"                      # gateway -> ESP32 B
TOPIC_RESP = "mct431/bench/resp"                    # ESP32 B -> gateway


def tcp_connect(ip: str, port: int) -> socket.socket:
    s = socket.create_connection((ip, port), timeout=CONNECT_TIMEOUT_S)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)     # send small messages at once
    return s


class SerialLink:
    """USB serial to ESP32 A. SLIP marks where each record ends."""

    def __init__(self, port: str, baud: int) -> None:
        self.port, self.baud = port, baud

    def open(self) -> None:
        self.ser = serial.serial_for_url(self.port, do_not_open=True, baudrate=self.baud, timeout=0.005)
        self.ser.dtr = self.ser.rts = False         # these lines can reset the board: keep them inactive
        self.ser.open()
        self.decoder = sp.SlipDecoder(sp.ATR_MAX_FRAME_LEN)
        self.received: list[bytes] = []

    def close(self) -> None:
        self.ser.close()

    def send(self, record: bytes) -> None:
        self.ser.write(sp.slip_encode(record))

    def recv(self, timeout: float):
        # The port itself waits at most 5 ms, so `timeout` is not needed: bench.py simply calls again.
        if not self.received:
            data = self.ser.read(1)
            if data:
                data += self.ser.read(self.ser.in_waiting)
            self.received += self.decoder.feed(data)
        return self.received.pop(0) if self.received else None


class TcpLink:
    """TCP to ESP32 B. A 4-byte length in front of each record marks where it ends."""

    def __init__(self, ip: str, port: int) -> None:
        self.ip, self.port = ip, port

    def open(self) -> None:
        self.sock = tcp_connect(self.ip, self.port)
        self.decoder = FrameDecoder()
        self.received: list[bytes] = []

    def close(self) -> None:
        self.sock.close()

    def send(self, record: bytes) -> None:
        self.sock.sendall(frame_encode(record))

    def recv(self, timeout: float):
        if not self.received and select.select([self.sock], [], [], timeout)[0]:
            data = self.sock.recv(4096)
            if not data:
                raise ConnectionError("ESP32 B closed the TCP connection")
            self.received += self.decoder.feed(data)
        return self.received.pop(0) if self.received else None


class UdpLink:
    """UDP to ESP32 B. One datagram is one record, so no framing is needed."""

    def __init__(self, ip: str, port: int) -> None:
        self.ip, self.port = ip, port

    def open(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect((self.ip, self.port))     # only remembers the address: UDP has no connection

    def close(self) -> None:
        self.sock.close()

    def send(self, record: bytes) -> None:
        self.sock.send(record)

    def recv(self, timeout: float):
        if select.select([self.sock], [], [], timeout)[0]:
            return self.sock.recv(2048)
        return None


class MqttLink:
    """MQTT through the broker. The answer is published by ESP32 B's own program, so the time measured
    includes ESP32 B's work. It is not the broker's acknowledgement."""

    def __init__(self, host: str, port: int, user: str, password: str, qos: int) -> None:
        self.host, self.port, self.user, self.password, self.qos = host, port, user, password, qos

    def open(self) -> None:
        self.received: queue.Queue = queue.Queue()
        ready = threading.Event()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.username_pw_set(self.user, self.password)
        self.client.on_socket_open = lambda c, u, sock: sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.client.on_connect = lambda c, u, flags, reason, props: c.subscribe(TOPIC_RESP, qos=1)
        self.client.on_subscribe = lambda c, u, mid, reasons, props: ready.set()
        self.client.on_message = lambda c, u, msg: self.received.put(msg.payload)
        self.client.connect(self.host, self.port)
        self.client.loop_start()                    # paho receives in its own thread
        if not ready.wait(CONNECT_TIMEOUT_S):
            self.close()
            raise ConnectionError("the MQTT broker did not accept the gateway (check MQTT_PASSWORD)")

    def close(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()

    def send(self, record: bytes) -> None:
        self.client.publish(TOPIC_REQ, record, qos=self.qos)

    def recv(self, timeout: float):
        try:
            return self.received.get(timeout=timeout)
        except queue.Empty:
            return None


class ModbusLink:
    """Modbus TCP to ESP32 B. The gateway is the client, ESP32 B is the server.

    Modbus only reads and writes registers, so one record needs at least two transactions:
      1. write request_id, length and the record to register 0
      2. read from register 100 until done_id equals our request_id (length 0 there = ESP32 B refused the record)
    A successful write is not taken as an answer, and an old answer has the wrong done_id.
    """

    REQUEST_ADDR, RESPONSE_ADDR = 0, 100
    WRITE, READ = 0x10, 0x03                        # function codes

    def __init__(self, ip: str, port: int) -> None:
        self.ip, self.port = ip, port
        self.request_id = 0
        self.transactions = 0                       # writes + reads, for the results

    def open(self) -> None:
        self.sock = tcp_connect(self.ip, self.port)
        self.received: list[bytes] = []

    def close(self) -> None:
        self.sock.close()

    def send(self, record: bytes) -> None:
        self.request_id = self.request_id % 65535 + 1               # 1..65535
        data = struct.pack(">HH", self.request_id, len(record)) + record
        registers = len(data) // 2                                  # a register is 2 bytes
        self._transaction(struct.pack(">BHHB", self.WRITE, self.REQUEST_ADDR, registers, len(data)) + data)

        give_up = time.perf_counter() + MODBUS_TIMEOUT_S
        while time.perf_counter() < give_up:
            reply = self._transaction(struct.pack(">BHH", self.READ, self.RESPONSE_ADDR, registers))
            done_id, length = struct.unpack(">HH", reply[2:6])
            if done_id == self.request_id:
                if length:
                    self.received.append(reply[6:6 + length])
                return
            time.sleep(0.002)

    def recv(self, timeout: float):
        if self.received:
            return self.received.pop(0)
        time.sleep(timeout)                                         # nothing can arrive by itself in Modbus
        return None

    def _transaction(self, pdu: bytes) -> bytes:
        """Sends one Modbus request and returns the reply (function code and data)."""
        header = struct.pack(">HHHB", self.request_id, 0, len(pdu) + 1, 1)
        self.sock.sendall(header + pdu)
        length = struct.unpack(">H", self._read_exact(7)[4:6])[0]
        reply = self._read_exact(length - 1)
        self.transactions += 1
        if reply[0] != pdu[0]:
            raise ConnectionError(f"Modbus exception {reply[1]}")
        return reply

    def _read_exact(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            part = self.sock.recv(n - len(data))
            if not part:
                raise ConnectionError("ESP32 B closed the Modbus connection")
            data += part
        return data

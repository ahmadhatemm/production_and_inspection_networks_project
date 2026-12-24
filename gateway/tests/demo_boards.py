"""Both ESP32 boards, simulated, to use the real gateway and dashboard without hardware. Started by demo.bat.

Type a or b and press Enter to unplug that board, and the same again to plug it back in.

It speaks the real protocols (SLIP and ATR on the "serial" port 7000, length-prefixed JSON on TCP 5000).
Times measured with it are times of this PC only: never use them as benchmark results.
"""
import json
import os
import re
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gw import serialproto as sp
from gw.bproto import FrameDecoder, frame_encode
from tests import mock_boards as mock

plugged = {"a": True, "b": True}


class BoardA:
    """The production station: makes a part every cycle, and holds it while the gateway's queue is full."""

    def __init__(self) -> None:
        self.state, self.seq, self.beats = "idle", 0, 0
        self.made = self.target = 0
        self.cycle = 1.0
        self.next_part = self.next_beat = self.next_try = 0.0
        self.waiting = None                         # the part the gateway has not accepted yet
        self.done = {}                              # cmd_id -> answer, so a repeated command runs once

    def send(self, conn, kind: int, ident: int, arg: int = 0) -> None:
        record = sp.atr_build(0, self.seq, sp.prod_encode(sp.ProdMsg(kind, ident, arg)))
        self.seq += 1
        conn.sendall(sp.slip_encode(record))

    def run(self) -> None:
        while True:
            if not plugged["a"]:
                self.__init__()                     # a board without power forgets everything
                time.sleep(0.2)
                continue
            with socket.create_server(("127.0.0.1", 7000)) as server:
                server.settimeout(0.2)
                while plugged["a"]:
                    try:
                        conn, _ = server.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        try:
                            self.serve(conn)
                        except OSError:
                            pass

    def serve(self, conn) -> None:
        conn.settimeout(0.01)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        decoder = sp.SlipDecoder(sp.ATR_MAX_FRAME_LEN)
        while plugged["a"]:
            try:
                data = conn.recv(4096)
                if not data:
                    return
            except socket.timeout:
                data = b""
            for record in decoder.feed(data):
                try:
                    test_id, _, payload = sp.atr_parse(record)
                except sp.AtrError:
                    continue
                if test_id != 0:
                    if mock.echo(record):
                        conn.sendall(sp.slip_encode(record))
                else:
                    self.on_message(conn, sp.prod_decode(payload))
            now = time.monotonic()
            if now >= self.next_beat:
                self.next_beat = now + 1
                self.beats += 1
                self.send(conn, sp.PM_HEARTBEAT, self.beats)
            if self.state == "running" and self.waiting is None and self.made < self.target and now >= self.next_part:
                self.made += 1
                self.waiting = self.made
                self.next_part = max(self.next_part + self.cycle, now)
                self.next_try = 0
            if self.waiting and self.state != "idle" and now >= self.next_try:
                self.next_try = now + 0.2
                self.send(conn, sp.PM_PART, self.waiting)

    def on_message(self, conn, m) -> None:
        if m.type == sp.PM_PART_ACK and m.id == self.waiting and m.arg == sp.ACK_ACCEPTED:
            self.waiting = None
        elif m.type == sp.PM_CMD:
            if m.id not in self.done:
                self.done[m.id] = self.command(m)
            answer = self.done[m.id]
            self.send(conn, sp.PM_CMD_ACK, m.id, sp.CMDACK_ACCEPTED if answer else sp.CMDACK_REJECTED)
            if answer:
                self.send(conn, sp.PM_CMD_DONE, m.id, answer)

    def command(self, m) -> int:
        finished = self.made >= self.target and self.waiting is None
        if m.arg == sp.CMD_START and (self.state == "idle" or finished):
            self.state, self.made, self.waiting = "running", 0, None
            self.cycle, self.target = m.value_a / 1000, m.value_b
            self.next_part = time.monotonic() + self.cycle
        elif m.arg == sp.CMD_PAUSE and self.state == "running":
            self.state = "paused"
        elif m.arg == sp.CMD_RESUME and self.state == "paused":
            self.state = "running"
            self.next_part = time.monotonic() + self.cycle
        elif m.arg == sp.CMD_STOP and self.state != "idle":
            self.state, self.waiting = "idle", None
        else:
            return 0
        return sp.EXPECTED_DONE[m.arg]


class BoardB:
    """The inspection station: decides PASS or FAIL with the rule it was sent."""

    def run(self) -> None:
        while True:
            if plugged["b"]:
                try:
                    with socket.create_connection(("127.0.0.1", 5000), timeout=1) as conn:
                        self.serve(conn)
                except OSError:
                    pass
            time.sleep(0.5)

    def serve(self, conn) -> None:
        def send(**msg) -> None:
            conn.sendall(frame_encode(json.dumps(msg).encode()))

        conn.settimeout(0.01)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        decoder, seq, next_beat = FrameDecoder(), 0, 0.0
        n = k = 1
        inspect, job, ready_at = 0.5, None, 0.0
        send(type="HELLO", device="esp32_b", fw="demo")
        while plugged["b"]:
            try:
                data = conn.recv(4096)
                if not data:
                    return
            except socket.timeout:
                data = b""
            now = time.monotonic()
            for body in decoder.feed(data):
                m = json.loads(body)
                if m["type"] == "CONFIG":
                    n, k, inspect = m["N"], m["K"], m["inspect_time_ms"] / 1000
                    send(type="ACK", ref="CONFIG", cmd_id=m["cmd_id"], status="accepted")
                    send(type="CONFIG_DONE", cmd_id=m["cmd_id"], N=n, K=k, inspect_time_ms=m["inspect_time_ms"])
                elif m["type"] == "JOB_REQ":
                    send(type="ACK", ref="JOB_REQ", job_id=m["job_id"], status="accepted")
                    if job is None or job["job_id"] != m["job_id"]:
                        job, ready_at = {"job_id": m["job_id"], "part_id": m["part_id"], "N": n, "K": k}, now + inspect
            if job and now >= ready_at:
                failed = (job["part_id"] + job["K"]) % job["N"] == 0
                send(type="JOB_RESULT", verdict="FAIL" if failed else "PASS", **job)
                job = None
            if now >= next_beat:
                next_beat = now + 1
                send(type="HEARTBEAT", seq=seq)
                seq += 1


def esp32b_password() -> str:
    """The broker password of the user esp32b, from the same file the real board uses."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "ESP32_B", "main", "secrets.h")
    try:
        with open(path, encoding="utf-8") as f:
            return re.search(r'MQTT_PASSWORD\s+"([^"]*)"', f.read())[1]
    except (OSError, TypeError):
        return ""


def main() -> None:
    tcp = mock.framed(FrameDecoder, frame_encode)
    for target, args in ((BoardA().run, ()), (BoardB().run, ()), (mock.udp, (6002,)),
                         (mock.tcp_server, (6001, tcp)), (mock.tcp_server, (5020, mock.modbus))):
        threading.Thread(target=target, args=args, daemon=True).start()
    try:
        mock.mqtt(sys.argv[1] if len(sys.argv) > 1 else esp32b_password())
    except OSError:
        print("No MQTT broker, so the two MQTT benchmarks will not work.")
    print(__doc__.split("\n\n")[1])
    while True:
        key = input("> ").strip().lower()
        if key in plugged:
            plugged[key] = not plugged[key]
            print(f"ESP32 {key.upper()} is {'plugged in' if plugged[key] else 'unplugged'}")


if __name__ == "__main__":
    main()

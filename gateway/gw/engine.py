"""The gateway's brain: batch states, inspection queue, acknowledgements, retries, duplicates and faults.

It does no input or output itself. Time is passed in as `now` (milliseconds) and everything leaves through `io`
(see _IO in app.py), so the tests can run it with a fake clock and fake boards.

The life of one part:
    ESP32 A sends PART          -> _on_part()       put it in the queue, answer ACCEPTED (or QUEUE_FULL)
    ESP32 B is free             -> _dispatch()      send JOB_REQ with a new job_id
    ESP32 B answers ACK         -> _on_b_ack()      the job is accepted, B is inspecting
    ESP32 B sends JOB_RESULT    -> _on_job_result() count PASS or FAIL, take the part out of the queue

Every command and job reports three separate events:
    delivered = the bytes were written,  accepted = the device agreed,  completed = the work is done
"""
from __future__ import annotations

import random
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Optional

from . import bench, bproto
from . import serialproto as sp
from .config import U32_MAX, Config

STAGES = ("delivered", "accepted", "completed")

# Which commands are allowed in which state
ALLOWED_STATES = {
    "batch/start": {"idle"},
    "batch/pause": {"running"},
    "batch/resume": {"paused"},
    "batch/stop": {"running", "paused"},
    "fault/clear": {"fault"},
    "config/inspection": {"idle", "paused"},
    "mode": {"idle"},
    "benchmark/start": {"idle"},
    "benchmark/stop": {"idle"},
}
COMMAND_NAMES = set(ALLOWED_STATES)


@dataclass(eq=False)
class Device:
    name: str
    connected: bool = False
    last_rx: Optional[int] = None       # time of its last valid message
    next_hb: int = 0                    # when to send it the next heartbeat
    hb_seq: int = 0


@dataclass(eq=False)
class Command:
    """An operator command. Start needs both devices, so a stage counts only when every device has reached it."""
    cmd_id: int
    name: str
    devices: list = field(default_factory=list)
    internal: bool = False              # sent by the gateway itself: the operator gets no events for it
    reached: dict = field(default_factory=lambda: {stage: set() for stage in STAGES})
    reported: set = field(default_factory=set)
    ended: bool = False                 # rejected or failed: nothing more is reported


@dataclass(eq=False)
class Part:
    """A part in the queue. While it is being inspected it is also self.job."""
    part_id: int
    job_id: Optional[int] = None
    n: int = 0                          # N, K and inspection time when the job was sent
    k: int = 0
    inspect_ms: int = 0
    delivered: bool = False
    ack_ms: Optional[int] = None        # when ESP32 B accepted the job
    rejects: int = 0
    retry_at: int = 0


@dataclass(eq=False)
class Request:
    """A message that needs an answer. Without one, the same bytes are sent again (4 times in all)."""
    dev: Device
    kind: str                           # "CMD" to ESP32 A, "CONFIG" or "JOB_REQ" to ESP32 B
    key: int                            # its cmd_id or job_id
    data: bytes
    text: str                           # for the log
    command: Optional[Command] = None   # None for a JOB_REQ
    expect: Any = None                  # what the device must report when it is done
    tries: int = 0
    deadline: int = 0


@dataclass
class Batch:
    target: int = 0
    produced: int = 0                   # highest part_id seen
    queued: int = 0                     # highest part_id taken into the queue
    inspected: int = 0
    accepted: int = 0                   # PASS
    rejected: int = 0                   # FAIL
    started_ms: int = 0


class Engine:
    def __init__(self, cfg: Config, io) -> None:
        self.cfg, self.io = cfg, io
        self.a, self.b = Device("esp32_a"), Device("esp32_b")
        self.state = "idle"             # idle, running, paused or fault
        self.mode = "production"        # or benchmark
        self.benchmark: Optional[Command] = None        # the benchmark/start command that is running now
        self.params = {"cycle_time_ms": cfg.default_cycle_time_ms, "inspect_time_ms": cfg.default_inspect_time_ms,
                       "N": None, "K": None}
        self.batch = Batch()
        self.queue: list[Part] = []     # the part being inspected stays at the front until its result comes
        self.blocked = False            # the queue is full, ESP32 A is waiting
        self.job: Optional[Part] = None                 # the part ESP32 B is working on
        self.old_job: Optional[tuple] = None            # (job_id, until): cancelled, but B may still be busy with it
        self.requests: list[Request] = []               # sent and not yet answered
        self.report: Optional[dict] = None
        self.fault: Optional[dict] = None
        # memory for recognising duplicates
        self.cmd_history: dict = {}                     # cmd_id -> (command, HTTP status, answer)
        self.done_jobs: deque = deque(maxlen=cfg.completed_memory)
        self.done_configs: deque = deque(maxlen=cfg.completed_memory)
        # links
        self.aframer = sp.AFramer()
        self.a_rx_seq: Optional[int] = None
        self.b_hello = False
        self.b_fw: Optional[str] = None
        self.b_wake_count: int = 0
        self.b_config: Optional[int] = None             # cmd_id of the newest CONFIG sent to B
        self.b_cfg_confirmed = False                    # B has confirmed it: jobs may be sent
        self.next_job_id = cfg.job_id_start if cfg.job_id_start is not None else random.randint(1, 2 ** 31)
        self.next_internal_cmd = cfg.internal_cmd_id_base
        self.stats: dict = defaultdict(int)             # counts of ignored messages
        self._last_status: Optional[dict] = None

    # ================================================================== small helpers

    def _event(self, text: str) -> None:
        self.io.log("EVT", text)

    def _ignore(self, stat: str, text: str) -> None:
        self.stats[stat] += 1
        self._event(text)

    def _emit(self, type_: str, **fields) -> dict:
        """Sends a message to the operator and returns it."""
        msg = {"v": 1, "type": type_, "ts": self.io.wall_ms(), **fields}
        self.io.emit(dict(msg))
        return msg

    def _set_state(self, new: str) -> None:
        if new != self.state:
            self._event(f"state {self.state} -> {new}")
            self.state = new

    def _cmd_event(self, cmd: Command, stage: str, reason: Optional[str] = None) -> None:
        extra = {"reason": reason} if reason else {}
        self._event(f"cmd_id={cmd.cmd_id} cmd={cmd.name} stage={stage}" + (f" reason={reason}" if reason else ""))
        self._emit("cmd_event", cmd_id=cmd.cmd_id, cmd=cmd.name, stage=stage, **extra)

    def _part_event(self, part_id: int, job_id: Optional[int], stage: str, **extra) -> None:
        self._event(f"part_id={part_id} job_id={job_id} stage={stage}" + "".join(f" {k}={v}" for k, v in extra.items()))
        self._emit("part_event", part_id=part_id, job_id=job_id, stage=stage, **extra)

    # ================================================================== what the operator sees

    def status(self, now: int) -> dict:
        b = self.batch
        return {
            "v": 1, "type": "status", "ts": self.io.wall_ms(), "state": self.state, "mode": self.mode,
            "batch": {"target": b.target, "produced": b.produced, "queued": len(self.queue),
                      "inspected": b.inspected, "accepted": b.accepted, "rejected": b.rejected},
            "queue": {"depth": len(self.queue), "capacity": self.cfg.queue_capacity, "blocked": self.blocked},
            "params": dict(self.params),
            "devices": {d.name: {"connected": d.connected,
                                 "heartbeat_age_ms": None if d.last_rx is None else max(0, now - d.last_rx)}
                        for d in (self.a, self.b)},
        }

    def take_dirty(self) -> bool:
        """True if the status has changed since the last call (not counting its time and the heartbeat ages)."""
        status = self.status(0)
        status["ts"] = 0
        for d in status["devices"].values():
            d["heartbeat_age_ms"] = 0
        changed = status != self._last_status
        self._last_status = status
        return changed

    def fault_message(self) -> Optional[dict]:
        """The current fault, for an operator who connects later."""
        return self.fault if self.state == "fault" else None

    def get_report(self) -> tuple[int, dict]:
        if self.report is None:
            return 409, self._error(None, "INVALID_STATE", "no completed batch yet")
        return 200, self.report

    @staticmethod
    def _error(cmd_id: Optional[int], code: str, message: str) -> dict:
        return {"ok": False, "cmd_id": cmd_id, "error": {"code": code, "message": message}}

    # ================================================================== operator commands (HTTP and MQTT)

    def handle_command(self, name: str, body: Any, now: int) -> tuple[int, dict]:
        """Checks and runs one command. Returns (HTTP status, answer)."""
        if name not in COMMAND_NAMES:
            return 404, self._error(None, "MALFORMED", f"unknown command {name}")
        if not isinstance(body, dict):
            return 400, self._error(None, "MALFORMED", "the request body must be a JSON object")
        cmd_id = bproto.u32(body.get("cmd_id"))
        if cmd_id is None:
            return 400, self._error(None, "MALFORMED", "cmd_id must be an integer from 0 to 4294967295")
        try:
            fields = self._validate(name, body)
        except ValueError as e:
            return 400, self._error(cmd_id, "MALFORMED", str(e))

        if cmd_id in self.cmd_history:                      # a duplicate: repeat the answer, do not run it again
            old_command, status, answer = self.cmd_history[cmd_id]
            if old_command != (name, fields):
                return 400, self._error(cmd_id, "MALFORMED", f"cmd_id {cmd_id} was already used for a different command")
            self._event(f"cmd_id={cmd_id} cmd={name} stage=duplicate (answer repeated, not executed again)")
            return status, {**answer, "duplicate": True}

        problem = self._why_not(name)
        if problem:
            status, code, message = problem
            answer = self._error(cmd_id, code, message)
        else:
            self._event(f"cmd_id={cmd_id} cmd={name} stage=accepted (by the gateway)")
            self._run_command(name, cmd_id, fields, now)
            status, answer = 200, {"ok": True, "cmd_id": cmd_id, "stage": "accepted", "state": self.state, "duplicate": False}
        self.cmd_history[cmd_id] = ((name, fields), status, answer)
        if len(self.cmd_history) > self.cfg.cmd_history:
            del self.cmd_history[next(iter(self.cmd_history))]      # forget the oldest
        return status, answer

    def _validate(self, name: str, body: dict) -> dict:
        """Returns the command's fields, or raises ValueError."""
        def integer(key: str, low: int, high: int) -> int:
            value = body.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{key} must be an integer from {low} to {high}")
            return value

        def choice(key: str, allowed: tuple) -> str:
            if body.get(key) not in allowed:
                raise ValueError(f"{key} must be one of {', '.join(allowed)}")
            return body[key]

        c = self.cfg
        if name == "batch/start":
            return {"target_parts": integer("target_parts", c.target_min, c.target_max),
                    "cycle_time_ms": integer("cycle_time_ms", c.time_min_ms, c.time_max_ms),
                    "inspect_time_ms": integer("inspect_time_ms", c.time_min_ms, c.time_max_ms)}
        if name == "config/inspection":
            return {"N": integer("N", 1, U32_MAX), "K": integer("K", 0, U32_MAX)}
        if name == "mode":
            return {"mode": choice("mode", ("production", "benchmark"))}
        if name == "benchmark/start":
            body = {"count": 500, "repetitions": 3, "fault": "none", **body}    # the project's test matrix
            return {"transport": choice("transport", bench.TRANSPORTS + ("all",)), "fault": choice("fault", bench.FAULTS),
                    "count": integer("count", 2, 10000), "repetitions": integer("repetitions", 1, 10)}
        return {}

    def _why_not(self, name: str) -> Optional[tuple]:
        """The reason a valid command cannot run now: (HTTP status, error code, message). None if it can."""
        if self.state not in ALLOWED_STATES[name]:
            return 409, "INVALID_STATE", f"{name.removeprefix('batch/')} is not valid in state {self.state}"
        if name == "batch/start":
            if self.mode != "production":
                return 409, "INVALID_STATE", "start is not valid in benchmark mode: set mode to production"
            if self.params["N"] is None:
                return 409, "INVALID_STATE", "the inspection rule is not set: send config/inspection (N, K) first"
        if name in ("mode", "benchmark/start") and self.benchmark:
            return 409, "INVALID_STATE", "a benchmark is running: wait for it, or send benchmark/stop"
        if name == "benchmark/start" and self.mode != "benchmark":
            return 409, "INVALID_STATE", "set mode to benchmark first"
        needed = {"batch/start": (self.a, self.b), "config/inspection": (self.b,)}.get(name, ())
        missing = [d.name for d in needed if not d.connected]
        if missing:
            return 503, "DEVICE_NOT_READY", f"not connected: {', '.join(missing)}"
        return None

    def _run_command(self, name: str, cmd_id: int, f: dict, now: int) -> None:
        if name == "batch/start":
            self.params.update(cycle_time_ms=f["cycle_time_ms"], inspect_time_ms=f["inspect_time_ms"])
            self.batch = Batch(target=f["target_parts"], started_ms=now)
            self.report = None
            self._set_state("running")
            cmd = Command(cmd_id, name, [self.a, self.b])
            self._send_config(cmd, now)
            self._send_a_cmd(cmd, sp.CMD_START, now, f["cycle_time_ms"], f["target_parts"])
        elif name == "batch/pause":
            self._set_state("paused")
            self._send_a_cmd(Command(cmd_id, name, [self.a]), sp.CMD_PAUSE, now)
        elif name == "batch/resume":
            self._set_state("running")
            self._send_a_cmd(Command(cmd_id, name, [self.a]), sp.CMD_RESUME, now)
            self._check_complete(now)                       # the last result may have come during the pause
        elif name == "batch/stop":
            self._drop_work(now)
            self._set_state("idle")
            self._send_a_cmd(Command(cmd_id, name, [self.a]), sp.CMD_STOP, now)
        elif name == "config/inspection":
            self.params.update(N=f["N"], K=f["K"])
            self._send_config(Command(cmd_id, name, [self.b]), now)
        elif name == "benchmark/start":
            self.benchmark = Command(cmd_id, name)
            self.io.start_benchmark(cmd_id, f)              # benchmark_done() reports its completion
        else:                                               # these are complete at once: no device is involved
            if name == "mode":
                self.mode = f["mode"]
            elif name == "fault/clear":
                self.fault = None
                self._set_state("idle")
            elif name == "benchmark/stop":
                self.io.stop_benchmark()
            self._cmd_event(Command(cmd_id, name), "completed")

    def benchmark_done(self, error: Optional[str]) -> None:
        cmd, self.benchmark = self.benchmark, None
        self._cmd_event(cmd, "failed" if error else "completed", error)

    # ================================================================== sending

    def _write(self, dev: Device, data: bytes, text: str) -> bool:
        ok = self.io.send_a(data) if dev is self.a else self.io.send_b(data)
        self.io.log("A-TX" if dev is self.a else "B-TX", text + ("" if ok else " NOT WRITTEN (not connected)"))
        return ok

    def _send_a(self, msg: sp.ProdMsg) -> None:
        frame, seq = self.aframer.build(msg)
        self._write(self.a, frame, f"seq={seq} {sp.describe(msg)}")

    def _send_b(self, body: bytes) -> None:
        self._write(self.b, body, body.decode("ascii"))

    def _send_a_cmd(self, cmd: Command, arg: int, now: int, value_a: int = 0, value_b: int = 0) -> None:
        msg = sp.ProdMsg(sp.PM_CMD, cmd.cmd_id, arg, value_a, value_b)
        frame, seq = self.aframer.build(msg)
        self._send_request(Request(self.a, "CMD", cmd.cmd_id, frame, f"seq={seq} {sp.describe(msg)}", cmd,
                                   expect=sp.EXPECTED_DONE[arg]), now)

    def _send_config(self, cmd: Command, now: int) -> None:
        values = (self.params["N"], self.params["K"], self.params["inspect_time_ms"])
        body = bproto.config(cmd.cmd_id, *values)
        self.b_config, self.b_cfg_confirmed = cmd.cmd_id, False
        self._send_request(Request(self.b, "CONFIG", cmd.cmd_id, body, body.decode("ascii"), cmd, expect=values), now)

    def _send_request(self, req: Request, now: int) -> None:
        """Sends a request, or sends it again."""
        if req.tries == 0:
            self.requests.append(req)
        req.tries += 1
        req.deadline = now + self.cfg.ack_timeout_ms
        if req.tries > 1:
            self.stats["retries"] += 1
        retry = f" RETRY {req.tries - 1} of {self.cfg.max_tries - 1} (same bytes)" if req.tries > 1 else ""
        if not self._write(req.dev, req.data, req.text + retry):
            return
        if req.command:
            self._reached(req.command, req.dev, "delivered")
        elif not self.job.delivered:
            self.job.delivered = True
            self._part_event(self.job.part_id, self.job.job_id, "delivered")

    def _find_request(self, kind: str, key: Optional[int]) -> Optional[Request]:
        return next((r for r in self.requests if r.kind == kind and r.key == key), None)

    def _reached(self, cmd: Command, dev: Device, stage: str) -> None:
        """One device has reached a stage. The operator is told when all devices of the command have."""
        cmd.reached[stage].add(dev)
        if cmd.internal or cmd.ended:
            return
        for s in STAGES:
            if s not in cmd.reported and cmd.reached[s] == set(cmd.devices):
                cmd.reported.add(s)
                self._cmd_event(cmd, s)

    def _end(self, cmd: Command, stage: str, reason: str) -> None:
        """The command was "rejected" by a device, or has "failed"."""
        if not cmd.internal and not cmd.ended:
            self._cmd_event(cmd, stage, reason)
        cmd.ended = True

    # ================================================================== faults

    def _enter_fault(self, code: str, dev: Device, message: str, now: int) -> None:
        """The safe state: stop everything and wait for the operator. Without a batch the problem is only logged."""
        if self.state not in ("running", "paused"):
            self._event(f"{code} {dev.name}: {message} (no batch is running, so no fault)")
            return
        self._set_state("fault")
        self._event(f"FAULT {code} device={dev.name}: {message}")
        self.fault = self._emit("fault", code=code, device=dev.name, message=message)
        self._drop_work(now)
        if self.a.connected:
            stop = Command(self.next_internal_cmd, "batch/stop", [self.a], internal=True)
            self.next_internal_cmd += 1
            self._send_a_cmd(stop, sp.CMD_STOP, now)

    def _drop_work(self, now: int) -> None:
        """Forget the queue and the job. ESP32 B may still finish that job, so remember to throw its result away."""
        if self.job:
            job, self.job = self.job, None
            self.requests = [r for r in self.requests if r.kind != "JOB_REQ"]
            c = self.cfg
            self.old_job = (job.job_id, now + job.inspect_ms + c.result_age_margin_ms + c.ack_timeout_ms * c.max_tries)
        self.queue.clear()
        self.blocked = False

    def _device_lost(self, dev: Device, now: int, why: str) -> None:
        dev.connected = False
        self._event(f"{dev.name} disconnected: {why}")
        for req in [r for r in self.requests if r.dev is dev]:
            self.requests.remove(req)
            if req.command:
                self._end(req.command, "failed", "device_lost")
        self._enter_fault("HEARTBEAT_LOST", dev, why, now)
        if dev is self.b:
            self.old_job = None                             # B gives up its job when the connection ends
            self.b_hello = self.b_cfg_confirmed = False
            self.io.close_b()

    # ================================================================== time

    def tick(self, now: int) -> None:
        """Called every few milliseconds."""
        c = self.cfg
        if self.io.a_open() and now >= self.a.next_hb:
            self._send_a(sp.ProdMsg(sp.PM_HEARTBEAT, self.a.hb_seq))
            self.a.hb_seq += 1
            self.a.next_hb = now + c.heartbeat_ms
        if self.b.connected and now >= self.b.next_hb:
            self._send_b(bproto.heartbeat(self.b.hb_seq))
            self.b.hb_seq += 1
            self.b.next_hb = now + c.heartbeat_ms

        for dev in (self.a, self.b):
            if dev.connected and now - dev.last_rx >= c.device_timeout_ms:
                self._device_lost(dev, now, f"no heartbeat for {now - dev.last_rx} ms")

        for req in list(self.requests):
            if req not in self.requests or now < req.deadline:
                continue
            if req.tries < c.max_tries:
                self._send_request(req, now)
                continue
            self.requests.remove(req)                       # never reported as a success
            if req.command:
                self._end(req.command, "failed", "retries_exhausted")
            self._enter_fault("RETRIES_EXHAUSTED", req.dev, f"no answer to {req.kind} id={req.key} after {c.max_tries} tries", now)

        if self.job and self._too_old(self.job, now):
            self._enter_fault("STALE_RESULT", self.b, f"no result for job_id={self.job.job_id} in time", now)
        self._dispatch(now)

    def _too_old(self, job: Part, now: int) -> bool:
        return job.ack_ms is not None and now - job.ack_ms > job.inspect_ms + self.cfg.result_age_margin_ms

    # ================================================================== from ESP32 A (USB serial)

    def on_a_frame(self, raw: bytes, now: int) -> None:
        """One ATR record, SLIP already removed."""
        try:
            test_id, seq, payload = sp.atr_parse(raw)
        except sp.AtrError as e:
            self._ignore("a_bad_frames", f"frame from esp32_a discarded: {e}")
            return
        if test_id != sp.ATR_TEST_ID_PRODUCTION:
            self._ignore("a_other_test_id", f"frame with test_id={test_id} ignored: not production")
            return
        if len(payload) != sp.ATR_PROD_PAYLOAD_LEN:
            self._ignore("a_bad_frames", f"production frame with {len(payload)} payload bytes ignored")
            return
        msg = sp.prod_decode(payload)
        self.io.log("A-RX", f"seq={seq} {sp.describe(msg)}")
        if self.a_rx_seq is not None and seq not in (self.a_rx_seq, self.a_rx_seq + 1):
            self._ignore("a_seq_jumps", f"esp32_a seq jumped from {self.a_rx_seq} to {seq}")
        self.a_rx_seq = seq
        self._heard_from(self.a, now)

        if msg.type == sp.PM_PART:
            self._on_part(msg.id)
        elif msg.type in (sp.PM_CMD_ACK, sp.PM_CMD_DONE):
            self._on_a_answer(msg, now)
        elif msg.type != sp.PM_HEARTBEAT:
            self._ignore("a_unexpected_type", f"message type {msg.type} from esp32_a ignored")
        self._dispatch(now)

    def note_a_slip_drop(self) -> None:
        self._ignore("a_slip_drops", "damaged SLIP packet from esp32_a dropped")

    def _heard_from(self, dev: Device, now: int) -> None:
        dev.last_rx = now
        if not dev.connected:
            dev.connected = True
            self._event(f"{dev.name} connected")

    def _on_part(self, part_id: int) -> None:
        b = self.batch
        if self.state not in ("running", "paused") or not 1 <= part_id <= b.target:
            self._ignore("parts_ignored", f"part_id={part_id} ignored: not part of a running batch")
            return
        if part_id <= b.queued:                             # A did not get our answer: repeat it, do not queue it twice
            self._ignore("part_duplicates", f"part_id={part_id} stage=duplicate (answer repeated)")
            self._send_a(sp.ProdMsg(sp.PM_PART_ACK, part_id, sp.ACK_ACCEPTED))
            return
        if part_id > b.produced:
            b.produced = part_id
            self._part_event(part_id, None, "produced")
        self.blocked = len(self.queue) >= self.cfg.queue_capacity
        if self.blocked:                                    # A keeps this part and offers it again
            self._send_a(sp.ProdMsg(sp.PM_PART_ACK, part_id, sp.ACK_QUEUE_FULL))
            return
        self.queue.append(Part(part_id))
        b.queued = part_id
        self._send_a(sp.ProdMsg(sp.PM_PART_ACK, part_id, sp.ACK_ACCEPTED))
        self._part_event(part_id, None, "queued")

    def _on_a_answer(self, msg: sp.ProdMsg, now: int) -> None:
        """CMD_ACK (accepted or rejected) or CMD_DONE (the state A is in now)."""
        req = self._find_request("CMD", msg.id)
        if req is None:
            self._ignore("stale_acks", f"{sp.describe(msg)}: nothing is waiting for it")
            return
        if msg.type == sp.PM_CMD_ACK and msg.arg == sp.CMDACK_ACCEPTED:
            self._reached(req.command, self.a, "accepted")
            return
        self.requests.remove(req)
        if msg.type == sp.PM_CMD_DONE and msg.arg == req.expect:
            self._reached(req.command, self.a, "accepted")  # in case its CMD_ACK was lost
            self._reached(req.command, self.a, "completed")
            return
        self._end(req.command, "rejected", "device_rejected")
        self._enter_fault("PROTOCOL_ERROR", self.a, f"unexpected answer: {sp.describe(msg)}", now)

    # ================================================================== from ESP32 B (TCP)

    def on_b_message(self, body: bytes, now: int) -> None:
        """One JSON message, length prefix already removed."""
        self.io.log("B-RX", body.decode("utf-8", "replace"))
        msg = bproto.parse(body)
        if msg is None:
            self._ignore("b_malformed", "message from esp32_b is not a JSON object with a type: ignored")
        elif msg["type"] == "HELLO":
            self._on_b_hello(msg, now)
        elif not self.b_hello:
            self._ignore("b_before_hello", f"{msg['type']} before HELLO ignored")
        else:
            self._heard_from(self.b, now)
            if msg["type"] == "ACK":
                self._on_b_ack(msg, now)
            elif msg["type"] == "CONFIG_DONE":
                self._on_config_done(msg, now)
            elif msg["type"] == "JOB_RESULT":
                self._on_job_result(msg, now)
            elif msg["type"] == "OTA_STATUS":
                self._event(f"esp32_b OTA status={msg.get('status')} version={msg.get('version')} detail={msg.get('detail', '')}")
                self._emit("ota_status", **{k: v for k, v in msg.items() if k != "type"})
            elif msg["type"] == "SLEEP":
                self._event(f"esp32_b entering Deep Sleep reason={msg.get('reason')} wake_s={msg.get('wake_s')}")
                self._emit("device_sleep", device=self.b.name, **{k: v for k, v in msg.items() if k != "type"})
            elif msg["type"] != "HEARTBEAT":
                self._ignore("b_unexpected_type", f"message type {msg['type']} from esp32_b ignored")
            self._dispatch(now)

    def on_b_closed(self, now: int) -> None:
        """The TCP connection has ended."""
        self.b_hello = False
        if self.b.connected:
            self._device_lost(self.b, now, "connection closed")

    def _on_b_hello(self, msg: dict, now: int) -> None:
        if msg.get("device") != self.b.name:
            self._event(f"HELLO from {msg.get('device')!r}: connection dropped")
            self.io.close_b()
            return
        if self.b.connected:
            self._device_lost(self.b, now, "second HELLO on one connection")
            return
        self.b_hello = True
        self.b_fw = str(msg.get("fw")) if msg.get("fw") is not None else None
        self.b_wake_count = int(msg.get("wake_count", 0)) if isinstance(msg.get("wake_count"), int) else 0
        self.b.next_hb, self.b.hb_seq = now, 0
        self._heard_from(self.b, now)
        if self.params["N"] is not None:                    # a board that has just started knows no N, K or time
            cmd = Command(self.next_internal_cmd, "config/inspection", [self.b], internal=True)
            self.next_internal_cmd += 1
            self._send_config(cmd, now)

    def _on_b_ack(self, msg: dict, now: int) -> None:
        """B accepts or rejects a CONFIG or a JOB_REQ."""
        ref, accepted, reason = msg.get("ref"), msg.get("status") == "accepted", str(msg.get("reason") or "rejected")
        req = self._find_request(ref, bproto.u32(msg.get("cmd_id" if ref == "CONFIG" else "job_id")))
        if req is None or req.dev is not self.b:
            self._ignore("stale_acks", f"ACK for {ref}: nothing is waiting for it")
        elif ref == "CONFIG" and accepted:
            self._reached(req.command, self.b, "accepted")  # the request stays until CONFIG_DONE comes
        elif ref == "CONFIG":
            self.requests.remove(req)
            self._end(req.command, "rejected", reason)
            self._enter_fault("PROTOCOL_ERROR", self.b, f"esp32_b rejected CONFIG: {reason}", now)
        elif accepted:
            self._job_accepted(now)
        else:
            self._job_rejected(reason, now)

    def _on_config_done(self, msg: dict, now: int) -> None:
        cmd_id = bproto.u32(msg.get("cmd_id"))
        req = self._find_request("CONFIG", cmd_id)
        if req is None:                                     # a repeat, because our ACK was lost: answer it again
            known = cmd_id in self.done_configs
            self._send_b(bproto.ack("CONFIG_DONE", "cmd_id", cmd_id or 0, known, "stale"))
            return
        self.requests.remove(req)
        ok = req.expect == tuple(bproto.u32(msg.get(key)) for key in ("N", "K", "inspect_time_ms"))
        self._send_b(bproto.ack("CONFIG_DONE", "cmd_id", cmd_id, ok, "mismatch"))
        if not ok:
            self._end(req.command, "rejected", "config_mismatch")
            self._enter_fault("PROTOCOL_ERROR", self.b, f"esp32_b did not apply {req.expect}", now)
            return
        self.done_configs.append(cmd_id)
        if cmd_id == self.b_config:
            self.b_cfg_confirmed = True
        self._reached(req.command, self.b, "accepted")
        self._reached(req.command, self.b, "completed")

    # ================================================================== jobs: one part at a time goes to ESP32 B

    def _dispatch(self, now: int) -> None:
        """Sends the first part of the queue to ESP32 B, if B is free."""
        if self.old_job and now >= self.old_job[1]:
            self.old_job = None
        ready = self.state == "running" and self.b.connected and self.b_cfg_confirmed and not self.job and not self.old_job
        if not ready or not self.queue or now < self.queue[0].retry_at:
            return
        job = self.job = self.queue[0]
        if job.job_id is None:
            job.job_id = self.next_job_id
            self.next_job_id += 1
        job.n, job.k, job.inspect_ms = self.params["N"], self.params["K"], self.params["inspect_time_ms"]
        body = bproto.job_req(job.job_id, job.part_id)
        self._send_request(Request(self.b, "JOB_REQ", job.job_id, body, body.decode("ascii")), now)

    def _job_accepted(self, now: int) -> None:
        self.requests = [r for r in self.requests if r.kind != "JOB_REQ"]
        self.job.ack_ms = now
        self._part_event(self.job.part_id, self.job.job_id, "accepted")

    def _job_rejected(self, reason: str, now: int) -> None:
        """The part stays first in the queue and is offered again a little later, a limited number of times."""
        job, self.job = self.job, None
        self.requests = [r for r in self.requests if r.kind != "JOB_REQ"]
        self._part_event(job.part_id, job.job_id, "rejected", reason=reason)
        job.rejects += 1
        job.retry_at = now + self.cfg.job_reject_retry_ms
        if reason in ("abandoned", "id_conflict"):
            job.job_id = None                               # B knows this job_id already: use a new one
        if job.rejects >= self.cfg.job_reject_limit:
            self._enter_fault("PROTOCOL_ERROR", self.b, f"esp32_b rejected part_id={job.part_id} {job.rejects} times: {reason}", now)

    def _on_job_result(self, msg: dict, now: int) -> None:
        job, job_id = self.job, bproto.u32(msg.get("job_id"))

        def answer(accepted: bool, reason: Optional[str] = None) -> None:
            self._send_b(bproto.ack("JOB_RESULT", "job_id", job_id, accepted, reason))

        if job_id is None:
            self._ignore("b_bad_fields", "JOB_RESULT without a valid job_id ignored")
            return
        if job_id in self.done_jobs:                        # a repeat, because our ACK was lost: do not count it twice
            self._event(f"job_id={job_id} stage=duplicate (ACK repeated)")
            answer(True)
            return
        if job is None or job_id != job.job_id:
            answer(False, "stale")
            if self.old_job and job_id == self.old_job[0]:
                self._event(f"job_id={job_id} result discarded: the job was cancelled")
                self.old_job = None
            else:
                self._enter_fault("STALE_RESULT", self.b, f"result for unknown job_id={job_id}", now)
            return

        if job.ack_ms is None:                              # the ACK was lost, but a result proves B accepted the job
            self._job_accepted(now)
        same_job = (job.part_id, job.n, job.k) == tuple(bproto.u32(msg.get(key)) for key in ("part_id", "N", "K"))
        if not same_job or msg.get("verdict") not in ("PASS", "FAIL"):
            answer(False, "mismatch")
            self._enter_fault("PROTOCOL_ERROR", self.b, f"wrong JOB_RESULT for job_id={job_id}", now)
            return
        if self._too_old(job, now):
            answer(False, "stale")
            self._enter_fault("STALE_RESULT", self.b, f"result for job_id={job_id} came too late", now)
            return

        answer(True)
        self.done_jobs.append(job_id)
        self.queue.remove(job)
        self.job = None
        self.batch.inspected += 1
        if msg["verdict"] == "PASS":
            self.batch.accepted += 1
        else:
            self.batch.rejected += 1
        self._part_event(job.part_id, job_id, "completed", verdict=msg["verdict"])
        self._check_complete(now)

    def _check_complete(self, now: int) -> None:
        """A batch is complete when every target part has been produced and inspected."""
        b = self.batch
        if self.state != "running" or b.inspected != b.target:
            return
        self._set_state("idle")
        self._event(f"BATCH COMPLETE target={b.target} accepted={b.accepted} rejected={b.rejected}")
        self.report = self._emit("batch_complete", target=b.target, produced=b.produced, inspected=b.inspected,
                                 accepted=b.accepted, rejected=b.rejected, duration_ms=now - b.started_ms)

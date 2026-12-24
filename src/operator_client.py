"""MCT 431 Industrial Networks - Milestone 2
Python Operator Client (Person 3)

Mirrors `operator_client.js` with two pluggable transports behind one interface:
  - 'http': HTTP POST commands + WebSocket live telemetry (uses aiohttp)
  - 'mqtt': MQTT pub/sub (uses paho-mqtt if installed, or an injected mock adapter)

Emits the exact same normalized events:
  status, part_event, cmd_event, cmd_created, cmd_delivered, cmd_accepted,
  cmd_completed, cmd_rejected, cmd_retry, cmd_failed, batch_complete, fault,
  benchmark_result, heartbeat_timeout, log
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol

try:
    import aiohttp
except ImportError:  # pragma: no cover - aiohttp is in gateway/requirements.txt
    aiohttp = None  # type: ignore

U32_INTERNAL_BASE = 0xF0000000

DEFAULT_MQTT_TOPICS: Dict[str, str] = {
    "cmd_prefix": "mct431/cmd/",
    "reply": "mct431/reply",
    "status": "mct431/status",
    "events": "mct431/events",
}


class MqttAdapter(Protocol):
    """Minimal async-friendly interface satisfied by PahoMqttAdapter or test mocks."""

    def set_on_message(self, callback: Callable[[str, str], None]) -> None: ...
    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def subscribe(self, topic: str, qos: int = 1) -> None: ...
    async def publish(self, topic: str, payload: str, qos: int = 1) -> bool: ...


class PahoMqttAdapter:
    """Thin adapter around paho-mqtt (imported lazily so HTTP/mock tests work without it)."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 1883,
        client_id: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.client_id = client_id or f"operator-py-{random.randint(1000, 99999)}"
        self.username = username
        self.password = password
        self._on_message: Optional[Callable[[str, str], None]] = None
        self._client: Any = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_on_message(self, callback: Callable[[str, str], None]) -> None:
        self._on_message = callback

    async def connect(self) -> None:
        try:
            import paho.mqtt.client as mqtt  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "paho-mqtt is not installed. Run `pip install paho-mqtt` or pass a mock mqtt_adapter."
            ) from exc

        self._loop = asyncio.get_running_loop()
        connected = self._loop.create_future()

        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.client_id,
            clean_session=True,
        )
        if self.username is not None:
            client.username_pw_set(self.username, self.password)

        def on_connect(_c, _u, _f, reason_code, _properties):
            if not connected.done():
                if not reason_code.is_failure:
                    self._loop.call_soon_threadsafe(connected.set_result, True)
                else:
                    self._loop.call_soon_threadsafe(
                        connected.set_exception, ConnectionError(f"MQTT connect rejected ({reason_code})")
                    )

        def on_message(_c, _u, msg):
            if self._on_message is not None:
                text = msg.payload.decode("utf-8", errors="replace")
                self._loop.call_soon_threadsafe(self._on_message, msg.topic, text)

        client.on_connect = on_connect
        client.on_message = on_message
        client.connect_async(self.host, self.port, keepalive=30)
        client.loop_start()
        self._client = client
        await asyncio.wait_for(connected, timeout=5.0)

    async def disconnect(self) -> None:
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None

    async def subscribe(self, topic: str, qos: int = 1) -> None:
        if self._client is None:
            raise ConnectionError("MQTT client not connected")
        self._client.subscribe(topic, qos=qos)

    async def publish(self, topic: str, payload: str, qos: int = 1) -> bool:
        if self._client is None:
            return False
        info = self._client.publish(topic, payload, qos=qos)
        if qos > 0:
            await asyncio.to_thread(info.wait_for_publish, 2.0)
        return info.rc == 0


@dataclass
class CommandRecord:
    cmd_id: int
    cmd: str
    endpoint: str
    transport: str
    payload: Dict[str, Any]
    stage: str = "pending"
    attempts: int = 0
    created_mono: float = field(default_factory=time.monotonic)
    delivered_mono: Optional[float] = None
    accepted_mono: Optional[float] = None
    completed_mono: Optional[float] = None
    duplicate: bool = False
    error: Optional[Dict[str, Any]] = None
    accepted_future: asyncio.Future = field(default_factory=lambda: asyncio.get_running_loop().create_future())
    completed_future: asyncio.Future = field(default_factory=lambda: asyncio.get_running_loop().create_future())

    @property
    def accept_rtt_ms(self) -> Optional[float]:
        if self.accepted_mono is None:
            return None
        return (self.accepted_mono - self.created_mono) * 1000.0

    @property
    def deliver_rtt_ms(self) -> Optional[float]:
        if self.delivered_mono is None:
            return None
        return (self.delivered_mono - self.created_mono) * 1000.0

    @property
    def complete_rtt_ms(self) -> Optional[float]:
        if self.completed_mono is None:
            return None
        return (self.completed_mono - self.created_mono) * 1000.0


class OperatorClient:
    """Dual-transport (HTTP/WS and MQTT) operator client for MCT 431 Milestone 2."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 8080,
        transport: str = "http",
        timeout_ms: int = 500,
        max_retries: int = 3,
        heartbeat_timeout_ms: int = 3000,
        mqtt_host: Optional[str] = None,
        mqtt_port: int = 1883,
        mqtt_qos: int = 1,
        mqtt_username: Optional[str] = None,
        mqtt_password: Optional[str] = None,
        mqtt_client_id: Optional[str] = None,
        mqtt_topics: Optional[Dict[str, str]] = None,
        mqtt_adapter: Optional[MqttAdapter] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.transport = "mqtt" if transport == "mqtt" else "http"
        self.timeout_ms = timeout_ms
        self.max_retries = max_retries
        self.heartbeat_timeout_ms = heartbeat_timeout_ms

        self.base_url = f"http://{self.host}:{self.port}"
        self.ws_url = f"ws://{self.host}:{self.port}/ws"

        self.mqtt_qos = mqtt_qos
        self.mqtt_topics = {**DEFAULT_MQTT_TOPICS, **(mqtt_topics or {})}
        self._mqtt: Optional[MqttAdapter] = mqtt_adapter or PahoMqttAdapter(
            host=mqtt_host or self.host,
            port=mqtt_port,
            client_id=mqtt_client_id,
            username=mqtt_username,
            password=mqtt_password,
        )

        # starts from the clock (like operator_client.js), so a new run does not reuse the IDs of earlier commands
        self._next_cmd_id = int(time.time() * 1000) % 0xE0000000 + 1
        self.commands: Dict[int, CommandRecord] = {}
        self._pending_queries: Dict[str, asyncio.Future] = {}
        self._listeners: Dict[str, List[Callable[..., Any]]] = {}

        self.latest_status: Optional[Dict[str, Any]] = None
        self.connected = False
        self.last_heartbeat_mono = 0.0

        self._http_session: Optional[Any] = None
        self._ws_task: Optional[asyncio.Task] = None
        self._watchdog_task: Optional[asyncio.Task] = None
        self._bg_tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------
    # Event System
    # ------------------------------------------------------------------

    def on(self, event: str, callback: Callable[..., Any]) -> Callable[[], None]:
        self._listeners.setdefault(event, []).append(callback)
        return lambda: self.off(event, callback)

    def off(self, event: str, callback: Callable[..., Any]) -> None:
        cbs = self._listeners.get(event)
        if cbs and callback in cbs:
            cbs.remove(callback)

    def emit(self, event: str, data: Any = None) -> None:
        for cb in list(self._listeners.get(event, [])):
            cb(data)

    # ------------------------------------------------------------------
    # Lifecycle & Transport Switching
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        if self.transport == "mqtt":
            await self._connect_mqtt()
        else:
            await self._connect_http_ws()
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._heartbeat_watchdog())

    async def disconnect(self) -> None:
        self.connected = False
        if self._watchdog_task:
            self._watchdog_task.cancel()
            self._watchdog_task = None
        if self._ws_task:
            self._ws_task.cancel()
            self._ws_task = None
        for task in list(self._bg_tasks):
            task.cancel()
        self._bg_tasks.clear()
        if self._http_session is not None:
            await self._http_session.close()
            self._http_session = None
        if self.transport == "mqtt" and self._mqtt is not None:
            await self._mqtt.disconnect()

    async def set_transport(self, transport: str) -> None:
        next_t = "mqtt" if transport == "mqtt" else "http"
        await self.disconnect()
        self.transport = next_t
        self.emit("transport_changed", {"transport": self.transport})
        await self.connect()

    async def _connect_http_ws(self) -> None:
        if aiohttp is None:
            raise RuntimeError("aiohttp is required for HTTP/WS transport")
        if self._http_session is None:
            self._http_session = aiohttp.ClientSession()
        ready = asyncio.get_running_loop().create_future()
        self._ws_task = asyncio.create_task(self._ws_loop(ready))
        await asyncio.wait_for(ready, timeout=5.0)

    async def _ws_loop(self, ready: asyncio.Future) -> None:
        try:
            async with self._http_session.ws_connect(self.ws_url) as ws:
                self.connected = True
                self.last_heartbeat_mono = time.monotonic()
                if not ready.done():
                    ready.set_result(True)
                self.emit("ws_connected", {"url": self.ws_url, "transport": "http"})
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        self._handle_incoming_json(msg.data, "ws")
                    elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            self.emit("ws_error", exc)
        finally:
            self.connected = False
            self.emit("ws_disconnected", {"transport": "http"})

    async def _connect_mqtt(self) -> None:
        assert self._mqtt is not None
        self._mqtt.set_on_message(self._handle_mqtt_message)
        await self._mqtt.connect()
        t = self.mqtt_topics
        await self._mqtt.subscribe(t["status"], qos=0)
        await self._mqtt.subscribe(t["reply"], qos=1)
        await self._mqtt.subscribe(t["events"], qos=1)
        self.connected = True
        self.last_heartbeat_mono = time.monotonic()
        self.emit("ws_connected", {"transport": "mqtt"})
        self.emit("mqtt_connected", {"transport": "mqtt"})

    async def _heartbeat_watchdog(self) -> None:
        try:
            while True:
                await asyncio.sleep(0.5)
                if not self.connected:
                    continue
                age_ms = (time.monotonic() - self.last_heartbeat_mono) * 1000.0
                if age_ms > self.heartbeat_timeout_ms:
                    self.emit(
                        "heartbeat_timeout",
                        {
                            "time_since_last_ms": age_ms,
                            "limit_ms": self.heartbeat_timeout_ms,
                            "transport": self.transport,
                        },
                    )
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------------
    # Command ID & 3-Stage Lifecycle
    # ------------------------------------------------------------------

    def generate_cmd_id(self) -> int:
        cid = self._next_cmd_id
        self._next_cmd_id = (self._next_cmd_id + 1) & 0xFFFFFFFF
        if self._next_cmd_id == 0 or self._next_cmd_id >= U32_INTERNAL_BASE:
            self._next_cmd_id = 1
        return cid

    async def send_command(
        self,
        endpoint: str,
        cmd_name: str,
        payload: Optional[Dict[str, Any]] = None,
        cmd_id: Optional[int] = None,
    ) -> CommandRecord:
        cid = cmd_id if cmd_id is not None else self.generate_cmd_id()
        body = {**(payload or {}), "cmd_id": cid}
        record = CommandRecord(
            cmd_id=cid,
            cmd=cmd_name,
            endpoint=endpoint,
            transport=self.transport,
            payload=body,
        )
        self.commands[cid] = record
        self.emit("cmd_created", {"cmd_id": cid, "cmd": cmd_name, "transport": self.transport, "payload": body})

        coro = (
            self._execute_mqtt_with_retry(record)
            if self.transport == "mqtt"
            else self._execute_http_with_retry(record)
        )
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return record

    async def _execute_http_with_retry(self, record: CommandRecord) -> None:
        if self._http_session is None:
            self._http_session = aiohttp.ClientSession()
        url = f"{self.base_url}{record.endpoint}"
        timeout = aiohttp.ClientTimeout(total=self.timeout_ms / 1000.0)

        while record.attempts <= self.max_retries:
            record.attempts += 1
            attempt = record.attempts
            try:
                async with self._http_session.post(url, json=record.payload, timeout=timeout) as resp:
                    # STAGE 1: DELIVERED
                    record.delivered_mono = time.monotonic()
                    record.stage = "delivered"
                    self.emit(
                        "cmd_delivered",
                        {
                            "cmd_id": record.cmd_id,
                            "cmd": record.cmd,
                            "transport": "http",
                            "attempt": attempt,
                            "status": resp.status,
                        },
                    )
                    data = await resp.json()
                    if 200 <= resp.status < 300 and data.get("ok"):
                        self._mark_accepted(record, data, bool(data.get("duplicate")))
                        return
                    err = data.get("error") or {"code": f"HTTP_{resp.status}", "message": "Rejected"}
                    self._mark_rejected(record, err, status=resp.status)
                    return
            except (asyncio.TimeoutError, Exception) as exc:
                reason = "TIMEOUT" if isinstance(exc, asyncio.TimeoutError) else "NETWORK_ERROR"
                if attempt <= self.max_retries:
                    self.emit(
                        "cmd_retry",
                        {
                            "cmd_id": record.cmd_id,
                            "cmd": record.cmd,
                            "transport": "http",
                            "attempt": attempt,
                            "next_attempt": attempt + 1,
                            "reason": reason,
                        },
                    )
                    await asyncio.sleep(0.05)
                else:
                    self._mark_failed(
                        record,
                        "RETRIES_EXHAUSTED",
                        f"No ACK received after {self.max_retries + 1} attempts ({exc})",
                    )

    async def _execute_mqtt_with_retry(self, record: CommandRecord) -> None:
        if self._mqtt is None or not self.connected:
            self._mark_failed(record, "MQTT_DISCONNECTED", "MQTT client not connected")
            return

        topic = f"{self.mqtt_topics['cmd_prefix']}{record.cmd}"
        body = json.dumps({**record.payload, "cmd": record.cmd, "ts": int(time.time() * 1000)})

        while record.attempts <= self.max_retries:
            if record.stage in ("accepted", "completed", "rejected", "failed"):
                return
            record.attempts += 1
            attempt = record.attempts

            ok = await self._mqtt.publish(topic, body, qos=self.mqtt_qos)
            if ok and record.delivered_mono is None:
                # STAGE 1: DELIVERED (broker accepted publish / PUBACK)
                record.delivered_mono = time.monotonic()
                if record.stage == "pending":
                    record.stage = "delivered"
                self.emit(
                    "cmd_delivered",
                    {
                        "cmd_id": record.cmd_id,
                        "cmd": record.cmd,
                        "transport": "mqtt",
                        "attempt": attempt,
                        "qos": self.mqtt_qos,
                    },
                )

            try:
                await asyncio.wait_for(asyncio.shield(record.accepted_future), timeout=self.timeout_ms / 1000.0)
                return
            except asyncio.TimeoutError:
                if record.stage in ("accepted", "completed", "rejected", "failed"):
                    return
                if attempt <= self.max_retries:
                    self.emit(
                        "cmd_retry",
                        {
                            "cmd_id": record.cmd_id,
                            "cmd": record.cmd,
                            "transport": "mqtt",
                            "attempt": attempt,
                            "next_attempt": attempt + 1,
                            "reason": "TIMEOUT",
                        },
                    )
                else:
                    self._mark_failed(
                        record,
                        "RETRIES_EXHAUSTED",
                        f"No MQTT acceptance ACK after {self.max_retries + 1} attempts",
                    )
            except Exception:
                # accepted_future rejected by gateway cmd_event
                return

    def _mark_accepted(self, record: CommandRecord, data: Dict[str, Any], duplicate: bool = False) -> None:
        record.accepted_mono = time.monotonic()
        record.stage = "accepted"
        record.duplicate = duplicate
        self.emit(
            "cmd_accepted",
            {
                "cmd_id": record.cmd_id,
                "cmd": record.cmd,
                "transport": record.transport,
                "data": data,
                "duplicate": duplicate,
            },
        )
        if not record.accepted_future.done():
            record.accepted_future.set_result(data)

    def _mark_rejected(self, record: CommandRecord, error_obj: Dict[str, Any], status: Optional[int] = None) -> None:
        record.stage = "rejected"
        record.error = error_obj
        self.emit(
            "cmd_rejected",
            {
                "cmd_id": record.cmd_id,
                "cmd": record.cmd,
                "transport": record.transport,
                "status": status,
                "error": error_obj,
            },
        )
        err = RuntimeError(f"{error_obj.get('code', 'REJECTED')}: {error_obj.get('message', '')}")
        if not record.accepted_future.done():
            record.accepted_future.set_exception(err)
        if not record.completed_future.done():
            record.completed_future.set_exception(err)

    def _mark_failed(self, record: CommandRecord, code: str, message: str) -> None:
        record.stage = "failed"
        record.error = {"code": code, "message": message}
        self.emit(
            "cmd_failed",
            {
                "cmd_id": record.cmd_id,
                "cmd": record.cmd,
                "transport": record.transport,
                "error": record.error,
            },
        )
        err = RuntimeError(message)
        if not record.accepted_future.done():
            record.accepted_future.set_exception(err)
        if not record.completed_future.done():
            record.completed_future.set_exception(err)

    # ------------------------------------------------------------------
    # High-Level Commands
    # ------------------------------------------------------------------

    async def start_batch(
        self, target_parts: int = 20, cycle_time_ms: int = 1000, inspect_time_ms: int = 500, cmd_id: Optional[int] = None
    ) -> CommandRecord:
        return await self.send_command(
            "/api/v1/batch/start",
            "batch/start",
            {"target_parts": target_parts, "cycle_time_ms": cycle_time_ms, "inspect_time_ms": inspect_time_ms},
            cmd_id=cmd_id,
        )

    async def pause_batch(self, cmd_id: Optional[int] = None) -> CommandRecord:
        return await self.send_command("/api/v1/batch/pause", "batch/pause", {}, cmd_id=cmd_id)

    async def resume_batch(self, cmd_id: Optional[int] = None) -> CommandRecord:
        return await self.send_command("/api/v1/batch/resume", "batch/resume", {}, cmd_id=cmd_id)

    async def stop_batch(self, cmd_id: Optional[int] = None) -> CommandRecord:
        return await self.send_command("/api/v1/batch/stop", "batch/stop", {}, cmd_id=cmd_id)

    async def set_inspection_config(self, N: int = 5, K: int = 2, cmd_id: Optional[int] = None) -> CommandRecord:
        return await self.send_command("/api/v1/config/inspection", "config/inspection", {"N": N, "K": K}, cmd_id=cmd_id)

    async def clear_fault(self, cmd_id: Optional[int] = None) -> CommandRecord:
        return await self.send_command("/api/v1/fault/clear", "fault/clear", {}, cmd_id=cmd_id)

    async def set_mode(self, mode: str = "production", cmd_id: Optional[int] = None) -> CommandRecord:
        return await self.send_command("/api/v1/mode", "mode", {"mode": mode}, cmd_id=cmd_id)

    async def get_status(self) -> Dict[str, Any]:
        if self.transport == "mqtt" and self.latest_status is not None:
            return self.latest_status
        if self._http_session is None:
            self._http_session = aiohttp.ClientSession()
        async with self._http_session.get(f"{self.base_url}/api/v1/status") as resp:
            resp.raise_for_status()
            data = await resp.json()
            self.latest_status = data
            return data

    async def get_batch_report(self) -> Dict[str, Any]:
        if self._http_session is None:
            self._http_session = aiohttp.ClientSession()
        async with self._http_session.get(f"{self.base_url}/api/v1/batch/report") as resp:
            resp.raise_for_status()
            return await resp.json()

    # ------------------------------------------------------------------
    # Incoming Message Normalization
    # ------------------------------------------------------------------

    def _handle_mqtt_message(self, topic: str, raw_json: str) -> None:
        t = self.mqtt_topics
        if topic == t["reply"]:
            try:
                data = json.loads(raw_json)
            except json.JSONDecodeError as exc:
                self.emit("log", {"level": "error", "message": f"Failed to parse MQTT reply JSON: {exc}"})
                return
            if not isinstance(data, dict):
                return
            self.last_heartbeat_mono = time.monotonic()
            cid = data.get("cmd_id")
            if cid is None or cid not in self.commands:
                return
            record = self.commands[cid]
            status = data.get("status", 200 if data.get("ok") else 400)
            if 200 <= status < 300 and data.get("ok"):
                self._mark_accepted(record, data, bool(data.get("duplicate")))
            else:
                err = data.get("error") or {"code": f"HTTP_{status}", "message": data.get("message", "Rejected")}
                self._mark_rejected(record, err, status=status)
            return

        default_type = "status" if topic == t["status"] else None
        self._handle_incoming_json(raw_json, "mqtt", default_type)

    def _handle_incoming_json(self, raw_json: str, source: str, default_type: Optional[str] = None) -> None:
        try:
            msg = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            self.emit("log", {"level": "error", "message": f"Failed to parse {source.upper()} JSON: {exc}"})
            return
        if not isinstance(msg, dict):
            return
        if "v" in msg and msg["v"] != 1:
            return

        self.last_heartbeat_mono = time.monotonic()
        msg_type = msg.get("type") or default_type

        if msg_type == "status":
            self.latest_status = msg
            self.emit("status", msg)
        elif msg_type == "cmd_event":
            self._handle_cmd_event(msg)
            self.emit("cmd_event", msg)
        elif msg_type in ("part_event", "batch_complete", "fault", "benchmark_result"):
            self.emit(msg_type, msg)
        else:
            self.emit("unknown_message", msg)

    def _handle_cmd_event(self, msg: Dict[str, Any]) -> None:
        cid = msg.get("cmd_id")
        if cid is None or cid not in self.commands:
            return
        record = self.commands[cid]
        stage = msg.get("stage")
        if stage == "accepted":
            self._mark_accepted(record, msg, bool(msg.get("duplicate")))
        elif stage == "completed":
            record.stage = "completed"
            record.completed_mono = time.monotonic()
            self.emit(
                "cmd_completed",
                {"cmd_id": cid, "cmd": record.cmd, "transport": record.transport, "ts": msg.get("ts")},
            )
            if not record.completed_future.done():
                record.completed_future.set_result(msg)
        elif stage == "rejected":
            err = msg.get("error") or {"code": "REJECTED", "message": msg.get("reason", "Command rejected")}
            self._mark_rejected(record, err)
        elif stage == "failed":
            self._mark_failed(record, "FAILED", msg.get("reason", "Command failed downstream"))

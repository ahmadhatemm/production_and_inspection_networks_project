"""The operator side over MQTT, next to HTTP and WebSocket. It uses the same commands, checks and events.

    mct431/cmd/<command>   operator -> gateway   the same JSON body as HTTP, e.g. mct431/cmd/batch/start
    mct431/reply           gateway -> operator   the answer to each command, with its HTTP-style status code
    mct431/status          gateway -> operator   the "status" message
    mct431/events          gateway -> operator   every other WebSocket message (cmd_event, part_event, fault, ...)

Who may connect, and which topics each user may use, is decided by the broker (mosquitto/ folder).
Whether a command is valid is decided by the engine, exactly as for HTTP.
"""
from __future__ import annotations

import json

import paho.mqtt.client as mqtt

CMD_PREFIX = "mct431/cmd/"


class MqttBridge:
    def __init__(self, cfg, loop, run_command, log) -> None:
        self.cfg, self.loop, self.run_command, self.log = cfg, loop, run_command, log
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.username_pw_set(cfg.mqtt_user, cfg.mqtt_password)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message

    def start(self) -> None:
        self.client.connect_async(self.cfg.mqtt_host, self.cfg.mqtt_port)
        self.client.loop_start()                    # paho works in its own thread and reconnects by itself

    def stop(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()

    def publish(self, msg: dict) -> None:
        """Sends one gateway event to the operator."""
        if not self.client.is_connected():
            return                                  # do not pile up old events while the broker is away
        if msg["type"] == "status":
            self._send("mct431/status", msg, qos=0)     # repeated every second, so a lost one does not matter
        else:
            self._send("mct431/events", msg, qos=1)

    def _send(self, topic: str, msg: dict, qos: int) -> None:
        self.client.publish(topic, json.dumps(msg, separators=(",", ":")), qos=qos)

    # ---- called by paho, in paho's thread ----

    def _on_connect(self, client, userdata, flags, reason, properties) -> None:
        self.log("SYS", f"MQTT broker {self.cfg.mqtt_host}:{self.cfg.mqtt_port}: {reason}")
        client.subscribe(CMD_PREFIX + "#", qos=1)

    def _on_message(self, client, userdata, msg) -> None:
        # The engine must only be used from the gateway's own thread, so hand the message over.
        self.loop.call_soon_threadsafe(self._handle, msg)

    # ---- in the gateway's thread ----

    def _handle(self, msg) -> None:
        if msg.retain:                              # an old command stored by the broker: never run it
            self.log("OP-RX", f"MQTT {msg.topic} ignored: retained message")
            return
        name = msg.topic[len(CMD_PREFIX):]
        status, reply = self.run_command(name, msg.payload, f"MQTT {msg.topic}")
        self._send("mct431/reply", {"status": status, **reply}, qos=1)

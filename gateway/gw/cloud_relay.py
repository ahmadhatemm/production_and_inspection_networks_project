"""Bonus 2: Cross-network Cloud Relay (Hotspot A <-> Hotspot B) over MQTTS (TLS) + AES-256-GCM.

When ESP32 B and the Gateway are on two isolated networks (e.g. Hotspot A and Hotspot B),
direct LAN TCP :5000 is unreachable. Both sides connect outbound over TLS (port 8883) to
a shared cloud MQTT broker and exchange AES-256-GCM encrypted protocol frames on private
session topics:
    mct431/relay/<channel>/b2gw   ESP32 B -> Gateway
    mct431/relay/<channel>/gw2b   Gateway -> ESP32 B
"""
from __future__ import annotations

import asyncio
import os
import ssl
import threading
import time
from typing import Callable

import paho.mqtt.client as mqtt

from .crypto import CryptoError, PayloadCipher


class CloudRelay:
    def __init__(
        self,
        broker_host: str,
        broker_port: int,
        channel: str,
        cipher: PayloadCipher,
        loop: asyncio.AbstractEventLoop,
        on_message: Callable[[bytes], None],
        log: Callable[[str, str], None],
        use_tls: bool = True,
        username: str = "",
        password: str = "",
    ) -> None:
        self.broker_host = broker_host
        self.broker_port = broker_port
        self.channel = channel
        self.cipher = cipher
        self.loop = loop
        self.on_message = on_message
        self.log = log
        self.topic_rx = f"mct431/relay/{channel}/b2gw"
        self.topic_tx = f"mct431/relay/{channel}/gw2b"
        self._connected = False
        self._stopped = False
        self.rx_count = 0
        self.tx_count = 0

        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"mct431_gw_{os.urandom(4).hex()}",
        )
        if username:
            self.client.username_pw_set(username, password)
        if use_tls:
            self.client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    def start(self) -> None:
        self._stopped = False
        self.log("SYS", f"cloud relay connecting to {self.broker_host}:{self.broker_port} (channel={self.channel}, TLS+AES256-GCM)")

        def _connect_worker() -> None:
            while not self._stopped:
                try:
                    self.client.connect(self.broker_host, self.broker_port, keepalive=30)
                    self.client.loop_start()
                    return
                except Exception as e:
                    if not self._stopped:
                        self.loop.call_soon_threadsafe(self.log, "SYS", f"cloud relay connect retry: {e}")
                    time.sleep(2.0)

        threading.Thread(target=_connect_worker, daemon=True).start()

    def stop(self) -> None:
        self._stopped = True
        self._connected = False
        try:
            self.client.disconnect()
        except Exception:
            pass
        try:
            self.client.loop_stop()
        except Exception:
            pass

    def connected(self) -> bool:
        return self._connected and self.client.is_connected()

    def send(self, plaintext: bytes) -> bool:
        if not self.connected():
            return False
        try:
            encrypted = self.cipher.encrypt(plaintext)
            info = self.client.publish(self.topic_tx, encrypted, qos=1, retain=False)
            self.tx_count += 1
            return info.rc == mqtt.MQTT_ERR_SUCCESS
        except Exception as e:
            self.log("SYS", f"cloud relay send failed: {e}")
            return False

    def _on_connect(self, client, userdata, flags, reason, properties) -> None:
        self._connected = not reason.is_failure
        self.loop.call_soon_threadsafe(
            self.log, "SYS", f"cloud relay {self.broker_host}:{self.broker_port} connected ({reason}), sub {self.topic_rx}"
        )
        if self._connected:
            client.subscribe(self.topic_rx, qos=1)

    def _on_disconnect(self, client, userdata, flags, reason, properties) -> None:
        self._connected = False
        if not self._stopped:
            self.loop.call_soon_threadsafe(self.log, "SYS", f"cloud relay disconnected ({reason})")

    def _on_message(self, client, userdata, msg) -> None:
        if msg.retain:
            return
        try:
            plaintext = self.cipher.decrypt(bytes(msg.payload))
        except CryptoError as e:
            self.loop.call_soon_threadsafe(self.log, "CRYPTO", f"cloud relay dropped frame: {e}")
            return
        self.rx_count += 1
        self.loop.call_soon_threadsafe(self.on_message, plaintext)

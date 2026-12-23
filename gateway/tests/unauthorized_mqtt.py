"""Milestone 2 security test: commands from an unauthorised client must be rejected.

    python tests/unauthorized_mqtt.py ESP32B_PASSWORD

Run it while the broker and the gateway are running. Neither command may appear in the gateway's log.
"""
import sys

import paho.mqtt.client as mqtt

COMMAND = '{"cmd_id":999,"mode":"benchmark"}'


def try_command(title: str, user: str, password: str) -> None:
    try:
        # MQTT v5, because in v5 the broker tells the sender that a message was refused
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        client.username_pw_set(user, password)
        client.on_connect = lambda c, u, f, reason, p: (print(f"{title}: connect -> {reason}"),
                                                        c.disconnect() if reason.is_failure
                                                        else c.publish("mct431/cmd/mode", COMMAND, qos=1))
        client.on_publish = lambda c, u, mid, reason, p: (print(f"{title}: command -> {reason}"), c.disconnect())
        client.connect("127.0.0.1", 1883)
        client.loop_forever(retry_first_connection=False)
    except OSError as e:
        print(f"{title}: {e}")


try_command("wrong password", "operator", "not-the-password")
try_command("known user without permission", "esp32b", sys.argv[1])

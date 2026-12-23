/* Benchmark over MQTT. See bench.h.
 * The broker (Mosquitto) runs on the gateway PC. ESP32 B is an ordinary client of it. */
#include <stdint.h>
#include <stdio.h>

#include "mqtt_client.h"

#include "bench.h"
#include "bench_echo.h"
#include "config.h"

static void on_mqtt_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    esp_mqtt_event_handle_t e = (esp_mqtt_event_handle_t)data;

    (void)arg;
    (void)base;
    if (id == MQTT_EVENT_CONNECTED) {
        printf("MQTT connected to the broker\n");
        esp_mqtt_client_subscribe(e->client, BENCH_TOPIC_REQ, 1);
    } else if (id == MQTT_EVENT_DATA) {
        uint8_t out[BENCH_MAX_RECORD];
        size_t len = bench_echo_record((const uint8_t *)e->data, (size_t)e->data_len, out, sizeof(out));

        if (len > 0) {      /* answer with the QoS the request had, so QoS 0 and QoS 1 can be compared */
            esp_mqtt_client_publish(e->client, BENCH_TOPIC_RESP, (const char *)out, (int)len, e->qos, 0);
        }
    }
}

void bench_mqtt_start(void)
{
    const esp_mqtt_client_config_t cfg = {
        .broker.address.uri = "mqtt://" GATEWAY_IP ":1883",
        .credentials.username = MQTT_USER,
        .credentials.authentication.password = MQTT_PASSWORD,
        .network.reconnect_timeout_ms = 2000,
    };
    esp_mqtt_client_handle_t client = esp_mqtt_client_init(&cfg);

    esp_mqtt_client_register_event(client, MQTT_EVENT_ANY, on_mqtt_event, NULL);
    esp_mqtt_client_start(client);      /* runs in its own task and reconnects by itself */
}

#include <stdio.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_random.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "mqtt_client.h"

#include "bonus_crypto.h"
#include "bonus_relay.h"
#include "config.h"
#include "link.h"

#define RELAY_RX_SLOTS 8
#define RELAY_MSG_CAP  512

typedef struct {
    uint16_t len;
    uint8_t  data[RELAY_MSG_CAP];
} relay_item_t;

static esp_mqtt_client_handle_t s_client = NULL;
static QueueHandle_t s_rx_queue = NULL;
static volatile bool s_connected = false;
static bool s_started = false;
static char s_topic_tx[96];
static char s_topic_rx[96];
static char s_client_id[48];

static void on_relay_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    esp_mqtt_event_handle_t e = (esp_mqtt_event_handle_t)data;

    (void)arg;
    (void)base;
    if (id == MQTT_EVENT_CONNECTED) {
        s_connected = true;
        esp_mqtt_client_subscribe(e->client, s_topic_rx, 1);
        net_say("[RELAY] MQTTS TLS connected to %s (sub %s)", RELAY_BROKER_URI, s_topic_rx);
    } else if (id == MQTT_EVENT_DISCONNECTED) {
        if (s_connected) {
            net_say("[RELAY] MQTTS disconnected, reconnecting...");
        }
        s_connected = false;
    } else if (id == MQTT_EVENT_DATA) {
        if (e->data_len <= 0 || e->data_len > (int)(RELAY_MSG_CAP + CRYPTO_OVERHEAD)) {
            return;
        }
        relay_item_t item;
        size_t plen = bonus_crypto_decrypt((const uint8_t *)e->data, (size_t)e->data_len,
                                           item.data, sizeof(item.data));
        if (plen == 0) {
            net_say("[CRYPTO] Relay dropped unencrypted/tampered frame (%d bytes)", e->data_len);
            return;
        }
        item.len = (uint16_t)plen;
        if (s_rx_queue != NULL) {
            xQueueSend(s_rx_queue, &item, 0);
        }
    }
}

void bonus_relay_start(void)
{
#if BONUS_RELAY_ENABLE
    if (s_started || RELAY_BROKER_URI[0] == '\0') {
        return;
    }
    s_started = true;
    snprintf(s_topic_tx, sizeof(s_topic_tx), "mct431/relay/%s/b2gw", RELAY_CHANNEL);
    snprintf(s_topic_rx, sizeof(s_topic_rx), "mct431/relay/%s/gw2b", RELAY_CHANNEL);
    snprintf(s_client_id, sizeof(s_client_id), "mct431_b_%08lx", (unsigned long)esp_random());

    if (s_rx_queue == NULL) {
        s_rx_queue = xQueueCreate(RELAY_RX_SLOTS, sizeof(relay_item_t));
    }

    const esp_mqtt_client_config_t cfg = {
        .broker.address.uri = RELAY_BROKER_URI,
        .broker.verification.crt_bundle_attach = esp_crt_bundle_attach,
        .credentials.client_id = s_client_id,
        .network.reconnect_timeout_ms = 2000,
        .network.timeout_ms = 8000,
        .session.keepalive = 30,
    };
    s_client = esp_mqtt_client_init(&cfg);
    if (s_client == NULL) {
        net_say("[RELAY] Failed to init MQTTS client");
        s_started = false;
        return;
    }
    esp_mqtt_client_register_event(s_client, MQTT_EVENT_ANY, on_relay_event, NULL);
    esp_mqtt_client_start(s_client);
#endif
}

void bonus_relay_stop(void)
{
    s_connected = false;
    if (s_client != NULL) {
        esp_mqtt_client_stop(s_client);
    }
}

bool bonus_relay_connected(void)
{
    return s_connected;
}

bool bonus_relay_send(const uint8_t *plain, size_t len)
{
    uint8_t enc[RELAY_MSG_CAP + CRYPTO_OVERHEAD];
    size_t elen;

    if (!s_connected || s_client == NULL || len > RELAY_MSG_CAP) {
        return false;
    }
    elen = bonus_crypto_encrypt(plain, len, enc, sizeof(enc));
    if (elen == 0) {
        return false;
    }
    return esp_mqtt_client_publish(s_client, s_topic_tx, (const char *)enc, (int)elen, 1, 0) >= 0;
}

bool bonus_relay_poll(uint8_t *out, size_t out_cap, size_t *out_len)
{
    relay_item_t item;

    if (s_rx_queue == NULL || xQueueReceive(s_rx_queue, &item, 0) != pdTRUE) {
        return false;
    }
    if (item.len > out_cap) {
        return false;
    }
    memcpy(out, item.data, item.len);
    *out_len = item.len;
    return true;
}

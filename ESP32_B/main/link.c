#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include "cJSON.h"
#include "link.h"

#ifdef ESP_PLATFORM
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "bonus_crypto.h"
#include "bonus_ota.h"
#include "bonus_relay.h"
#include "bonus_sleep.h"
static SemaphoreHandle_t s_tx_mutex = NULL;
#endif

typedef enum {
    TRANSPORT_NONE = 0,
    TRANSPORT_TCP,
    TRANSPORT_RELAY
} transport_t;

static const char *s_ip;                        /* the gateway */
static uint16_t    s_port;
static int         s_sock = -1;                 /* -1 = not connected */
static bool        s_broken;                    /* a send failed */
static transport_t s_transport = TRANSPORT_NONE;
static int         s_tcp_failures = 0;
static bool        s_tcp_encrypt = (BONUS_ENCRYPT_ENABLE != 0);
static bool        s_tcp_got_rx = false;
static uint8_t     s_rx[4 + STATION_MAX_BODY];  /* received bytes that are not a whole message yet */
static size_t      s_rx_len;

/* The station sends a message: encrypted (Bonus 3) if enabled, over LAN TCP or Cloud Relay. */
static void link_tx(const uint8_t *body, size_t len, void *ctx)
{
    (void)ctx;

#ifdef ESP_PLATFORM
    if (s_tx_mutex != NULL) {
        xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
    }
    if (s_transport == TRANSPORT_RELAY) {
        if (!bonus_relay_send(body, len)) {
            s_broken = true;
        }
        if (s_tx_mutex != NULL) {
            xSemaphoreGive(s_tx_mutex);
        }
        return;
    }
#endif

    if (s_sock < 0) {
#ifdef ESP_PLATFORM
        if (s_tx_mutex != NULL) {
            xSemaphoreGive(s_tx_mutex);
        }
#endif
        return;
    }

    uint8_t wire[4 + STATION_MAX_BODY];
    size_t wire_len = len;

#if defined(ESP_PLATFORM) && BONUS_ENCRYPT_ENABLE
    if (s_tcp_encrypt && bonus_crypto_ready()) {
        wire_len = bonus_crypto_encrypt(body, len, wire + 4, STATION_MAX_BODY);
        if (wire_len == 0) {
            s_broken = true;
            if (s_tx_mutex != NULL) {
                xSemaphoreGive(s_tx_mutex);
            }
            return;
        }
    } else
#endif
    {
        if (len > STATION_MAX_BODY) {
            s_broken = true;
#ifdef ESP_PLATFORM
            if (s_tx_mutex != NULL) {
                xSemaphoreGive(s_tx_mutex);
            }
#endif
            return;
        }
        memcpy(wire + 4, body, len);
    }

    wire[0] = (uint8_t)(wire_len >> 24);
    wire[1] = (uint8_t)(wire_len >> 16);
    wire[2] = (uint8_t)(wire_len >> 8);
    wire[3] = (uint8_t)wire_len;
    if (send(s_sock, wire, 4 + wire_len, 0) != (int)(4 + wire_len)) {
        s_broken = true;                        /* link_step closes the connection */
    }
#ifdef ESP_PLATFORM
    if (s_tx_mutex != NULL) {
        xSemaphoreGive(s_tx_mutex);
    }
#endif
}

void link_send_bonus_json(const char *json)
{
    if (json == NULL || s_transport == TRANSPORT_NONE) {
        return;
    }
    link_tx((const uint8_t *)json, strlen(json), NULL);
}

bool link_is_online(void)
{
    return s_transport != TRANSPORT_NONE;
}

/* Intercepts bonus control messages (OTA_UPDATE, FAULT_SLEEP) before station_on_message. */
static bool dispatch_incoming(station_t *st, const uint8_t *body, size_t len, uint32_t now)
{
#ifdef ESP_PLATFORM
    cJSON *msg = cJSON_ParseWithLength((const char *)body, len);
    if (msg != NULL) {
        const char *type = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(msg, "type"));
        if (type != NULL) {
            bonus_ota_mark_valid();
            if (strcmp(type, "CONFIG") == 0 || strcmp(type, "JOB_REQ") == 0) {
                bonus_sleep_note_activity(now);
            }
#if BONUS_OTA_ENABLE
            if (strcmp(type, "OTA_UPDATE") == 0) {
                const char *url = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(msg, "url"));
                const char *ver = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(msg, "version"));
                const char *sha = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(msg, "sha256"));
                st->last_rx_ms = now;
                bonus_sleep_note_activity(now);
                net_say("[OTA] Received OTA_UPDATE version=%s url=%s", ver ? ver : "ota", url ? url : "");
                bonus_ota_start(url, ver, sha);
                cJSON_Delete(msg);
                return true;
            }
#endif
#if BONUS_SLEEP_ENABLE
            if (strcmp(type, "FAULT_SLEEP") == 0) {
                const char *reason = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(msg, "reason"));
                const cJSON *sec_item = cJSON_GetObjectItemCaseSensitive(msg, "sleep_s");
                uint32_t sleep_s = cJSON_IsNumber(sec_item) ? (uint32_t)sec_item->valuedouble : SLEEP_WAKE_SECONDS;
                char reason_copy[32];
                snprintf(reason_copy, sizeof(reason_copy), "%s", reason ? reason : "sensor_fault");
                st->last_rx_ms = now;
                cJSON_Delete(msg);
                bonus_sleep_trigger(reason_copy, sleep_s);
                return true;
            }
#endif
        }
        cJSON_Delete(msg);
    }
#endif
    station_on_message(st, body, len, now);
    return true;
}

/* Returns a connected socket, or -1. Gives up after LINK_CONNECT_TIMEOUT_MS. */
static int connect_to_gateway(void)
{
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(s_port)};
    struct timeval connect_timeout = {.tv_sec = LINK_CONNECT_TIMEOUT_MS / 1000};
    struct timeval recv_timeout = {.tv_usec = LINK_POLL_MS * 1000};
    struct timeval send_timeout = {.tv_sec = 1};
    int yes = 1, error = 0;
    socklen_t error_len = sizeof(error);
    fd_set writable;
    int s = socket(AF_INET, SOCK_STREAM, 0);

    inet_pton(AF_INET, s_ip, &addr.sin_addr);

    fcntl(s, F_SETFL, O_NONBLOCK);
    connect(s, (struct sockaddr *)&addr, sizeof(addr));
    FD_ZERO(&writable);
    FD_SET(s, &writable);
    if (select(s + 1, NULL, &writable, NULL, &connect_timeout) <= 0) {
        error = ETIMEDOUT;
    } else {
        getsockopt(s, SOL_SOCKET, SO_ERROR, &error, &error_len);
    }
    if (error != 0) {
        net_say("cannot connect to %s:%u (%s), retrying", s_ip, (unsigned)s_port,
                error == ETIMEDOUT ? "no answer" : strerror(error));
        close(s);
        return -1;
    }
    fcntl(s, F_SETFL, 0);
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof(yes));
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &recv_timeout, sizeof(recv_timeout));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &send_timeout, sizeof(send_timeout));
    return s;
}

/* Passes every whole message in s_rx to the station. False if the connection must be closed. */
static bool handle_received(station_t *st)
{
    while (s_rx_len >= 4) {
        size_t len = ((size_t)s_rx[0] << 24) | ((size_t)s_rx[1] << 16) | ((size_t)s_rx[2] << 8) | s_rx[3];

        if (len > STATION_MAX_BODY) {
            net_say("bad message length %u: closing the connection", (unsigned)len);
            return false;
        }
        if (s_rx_len < 4 + len) {
            return true;                        /* the rest has not arrived yet */
        }

#if defined(ESP_PLATFORM) && BONUS_ENCRYPT_ENABLE
        if (s_tcp_encrypt && bonus_crypto_ready()) {
            uint8_t plain[STATION_MAX_BODY];
            size_t plen = bonus_crypto_decrypt(s_rx + 4, len, plain, sizeof(plain));
            if (plen == 0) {
                net_say("[CRYPTO] Rejected unencrypted or tampered TCP frame (%u bytes)", (unsigned)len);
            } else {
                s_tcp_got_rx = true;
                dispatch_incoming(st, plain, plen, now_ms());
            }
        } else
#endif
        {
            s_tcp_got_rx = true;
            dispatch_incoming(st, s_rx + 4, len, now_ms());
        }

        s_rx_len -= 4 + len;
        memmove(s_rx, s_rx + 4 + len, s_rx_len);
    }
    return true;
}

void link_init(station_t *st, const char *ip, uint16_t port)
{
    s_ip = ip;
    s_port = port;
    s_transport = TRANSPORT_NONE;
    s_tcp_failures = 0;
#ifdef ESP_PLATFORM
    if (s_tx_mutex == NULL) {
        s_tx_mutex = xSemaphoreCreateMutex();
    }
#endif
    st->tx = link_tx;
}

static void drop_link(station_t *st)
{
    if (s_sock >= 0) {
        close(s_sock);
        s_sock = -1;
    }
    s_transport = TRANSPORT_NONE;
    s_broken = false;
    s_rx_len = 0;
    station_on_disconnect(st);
}

void link_step(station_t *st)
{
    bool ok = true;

    if (s_transport == TRANSPORT_NONE) {
        if (net_ready()) {
#if defined(ESP_PLATFORM) && BONUS_RELAY_ENABLE
            bool try_relay = (BONUS_RELAY_FORCE != 0) || (s_tcp_failures >= RELAY_FALLBACK_TRIES);
            if (!try_relay) {
                s_sock = connect_to_gateway();
                if (s_sock >= 0) {
                    s_transport = TRANSPORT_TCP;
                    s_tcp_failures = 0;
                    s_tcp_got_rx = false;
                    s_broken = false;
                    s_rx_len = 0;
                    net_say("Connected via LAN TCP %s:%u (%s)", s_ip, (unsigned)s_port,
                            (BONUS_ENCRYPT_ENABLE && s_tcp_encrypt) ? "AES-256-GCM encrypted" : "plaintext M1/M2 fallback");
                    bonus_sleep_note_online(now_ms());
                    bonus_sleep_note_activity(now_ms());
                    station_on_connect(st, now_ms());
                    return;
                }
                s_tcp_failures++;
            }
            if (s_transport == TRANSPORT_NONE &&
                ((BONUS_RELAY_FORCE != 0) || (s_tcp_failures >= RELAY_FALLBACK_TRIES)) &&
                bonus_relay_connected()) {
                s_transport = TRANSPORT_RELAY;
                s_broken = false;
                net_say("[RELAY] Active transport: Cloud Relay MQTTS TLS + AES-256-GCM (channel=%s)", RELAY_CHANNEL);
                bonus_sleep_note_online(now_ms());
                bonus_sleep_note_activity(now_ms());
                station_on_connect(st, now_ms());
                return;
            }
            if (s_tcp_failures > RELAY_FALLBACK_TRIES + 3) {
                s_tcp_failures = 0;             /* periodically retry LAN TCP in case we moved back */
            }
#else
            s_sock = connect_to_gateway();
            if (s_sock >= 0) {
                s_transport = TRANSPORT_TCP;
                s_broken = false;
                s_rx_len = 0;
                station_on_connect(st, now_ms());
                return;
            }
#endif
        }
        usleep(LINK_RECONNECT_MS * 1000);
        return;
    }

    if (s_transport == TRANSPORT_TCP) {
        int n = (int)recv(s_sock, s_rx + s_rx_len, sizeof(s_rx) - s_rx_len, 0);
        if (n > 0) {
            s_rx_len += (size_t)n;
            ok = handle_received(st);
        } else if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK)) {
            ok = false;
        }
    }
#if defined(ESP_PLATFORM) && BONUS_RELAY_ENABLE
    else if (s_transport == TRANSPORT_RELAY) {
        uint8_t plain[STATION_MAX_BODY];
        size_t plen = 0;
        while (bonus_relay_poll(plain, sizeof(plain), &plen)) {
            dispatch_incoming(st, plain, plen, now_ms());
        }
        if (!bonus_relay_connected()) {
            ok = false;
        } else {
            usleep(LINK_POLL_MS * 1000);
        }
    }
#endif

    station_tick(st, now_ms());

    if (!ok || s_broken || st->drop_request || !net_ready()) {
        if (s_transport == TRANSPORT_TCP) {
#if defined(ESP_PLATFORM) && BONUS_ENCRYPT_ENABLE
            if (s_tcp_encrypt && !s_tcp_got_rx) {
                /* Gateway accepted TCP but did not answer encrypted HELLO: try M1/M2 plaintext next */
                s_tcp_encrypt = false;
                s_tcp_failures = 0;
                net_say("[CRYPTO] No encrypted reply from gateway; retrying in plaintext M1/M2 mode");
            } else {
                s_tcp_encrypt = true;           /* always prefer AES-256-GCM on fresh reconnects */
                if (!s_tcp_got_rx) {
                    s_tcp_failures++;
                }
            }
#else
            s_tcp_failures++;
#endif
        } else {
            s_tcp_failures = 0;
            s_tcp_encrypt = (BONUS_ENCRYPT_ENABLE != 0);
        }
        drop_link(st);
    }
}

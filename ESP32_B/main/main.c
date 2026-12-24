/*
 * MCT 431 project, ESP32 B: the inspection station (+ Milestone 2 Benchmarks & Bonuses 1-4).
 *
 * Bonuses integrated:
 *   1. Automatic Idle / Deep Sleep Mode (bonus_sleep.c)
 *   2. Cross-network Cloud Relay over MQTTS TLS (bonus_relay.c)
 *   3. End-to-End AES-256-GCM Payload Encryption (bonus_crypto.c)
 *   4. Over-The-Air (OTA) Wireless Firmware Updates (bonus_ota.c)
 *
 * Before building, copy secrets.example.h to secrets.h and fill it in.
 */
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/gpio.h"
#include "esp_err.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "nvs_flash.h"

#include "bench.h"
#include "bonus_crypto.h"
#include "bonus_ota.h"
#include "bonus_relay.h"
#include "bonus_sleep.h"
#include "config.h"
#include "link.h"
#include "station.h"

#define LED_GPIO  2                     /* blue LED on many DevKit boards; -1 if yours has none */

static station_t s_station;
static volatile bool s_ip_ready;        /* set by the Wi-Fi event handler */

uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

/* ---- evidence log ----------------------------------------------------- */

static void log_cb(const char *tag, const char *text, size_t len, void *ctx)
{
    (void)ctx;
    printf("[%10lu ms] %-3s %.*s\n", (unsigned long)now_ms(), tag, (int)len, text);
}

void net_say(const char *fmt, ...)
{
    char line[192];
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    printf("[%10lu ms] NET %s\n", (unsigned long)now_ms(), line);
}

/* ---- LED -------------------------------------------------------------- */

static void led_setup(void)
{
#if LED_GPIO >= 0
    gpio_reset_pin((gpio_num_t)LED_GPIO);
    gpio_set_direction((gpio_num_t)LED_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level((gpio_num_t)LED_GPIO, 0);
#endif
}

/* off = disconnected, steady on = connected & idle, fast blink = inspecting/OTA */
static void led_update(void)
{
#if LED_GPIO >= 0
    station_state_t state = station_state(&s_station);
    bool on = false;

    if (bonus_ota_in_progress()) {
        on = ((now_ms() / 60u) % 2u) == 0u;
    } else {
        on = (state == STATION_IDLE) || (state == STATION_INSPECTING && (now_ms() / 100u) % 2u == 0u);
    }
    gpio_set_level((gpio_num_t)LED_GPIO, on);
#endif
}

bool net_ready(void)
{
    return s_ip_ready;
}

/* ---- Wi-Fi ------------------------------------------------------------ */

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        net_say("Wi-Fi started, joining \"%s\"", WIFI_SSID);
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        const wifi_event_sta_disconnected_t *d = (const wifi_event_sta_disconnected_t *)data;

        s_ip_ready = false;
        net_say("Wi-Fi not connected to \"%s\" (reason %d), retrying", WIFI_SSID, (int)d->reason);
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *e = (const ip_event_got_ip_t *)data;

        s_ip_ready = true;
        net_say("Wi-Fi joined, board IP " IPSTR ", router " IPSTR, IP2STR(&e->ip_info.ip), IP2STR(&e->ip_info.gw));
        bonus_relay_start();            /* start MQTTS TLS relay once IP & DNS are ready */
    }
}

static void wifi_start(void)
{
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    wifi_config_t wc;
    esp_err_t e = nvs_flash_init();

    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        e = nvs_flash_init();
    }
    ESP_ERROR_CHECK(e);

    e = esp_netif_init();
    if (e != ESP_OK && e != ESP_ERR_INVALID_STATE) {
        ESP_ERROR_CHECK(e);
    }
    e = esp_event_loop_create_default();
    if (e != ESP_OK && e != ESP_ERR_INVALID_STATE) {
        ESP_ERROR_CHECK(e);
    }
    if (esp_netif_get_handle_from_ifkey("WIFI_STA_DEF") == NULL) {
        esp_netif_create_default_wifi_sta();
    }
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL));

    memset(&wc, 0, sizeof(wc));
    strncpy((char *)wc.sta.ssid, WIFI_SSID, sizeof(wc.sta.ssid) - 1);
    strncpy((char *)wc.sta.password, WIFI_PASSWORD, sizeof(wc.sta.password) - 1);
    wc.sta.threshold.authmode = (strlen(WIFI_PASSWORD) == 0) ? WIFI_AUTH_OPEN : WIFI_AUTH_WPA2_PSK;
    wc.sta.pmf_cfg.capable = true;
    wc.sta.pmf_cfg.required = false;

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wc));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
}

void esp32b_init(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    net_say("ESP32 B fw=%s starting: Wi-Fi \"%s\", gateway %s:%d (enc=%d relay=%d sleep=%d ota=%d)",
            FW_VERSION, WIFI_SSID, GATEWAY_IP, GATEWAY_PORT,
            BONUS_ENCRYPT_ENABLE, BONUS_RELAY_ENABLE, BONUS_SLEEP_ENABLE, BONUS_OTA_ENABLE);
    if (strcmp(WIFI_SSID, "CHANGE_ME") == 0) {
        net_say("WARNING: no Wi-Fi name set. Copy secrets.example.h to secrets.h, edit it, then build and flash again.");
    }

    led_setup();
    bonus_ota_init();
    bonus_sleep_init();

    if (bonus_crypto_init(BONUS_AES_KEY_HEX)) {
        net_say("[CRYPTO] AES-256-GCM initialized (32-byte key, 12-byte TRNG nonce, 16-byte tag)");
    } else {
        net_say("[CRYPTO] WARNING: invalid BONUS_AES_KEY_HEX");
    }

    station_init(&s_station, NULL, log_cb, NULL);
    link_init(&s_station, GATEWAY_IP, GATEWAY_PORT);
    wifi_start();

    /* Milestone 2 benchmark listeners */
    xTaskCreate(bench_tcp_task, "bench_tcp", 4096, NULL, 5, NULL);
    xTaskCreate(bench_udp_task, "bench_udp", 4096, NULL, 5, NULL);
    xTaskCreate(bench_modbus_task, "bench_modbus", 4096, NULL, 5, NULL);
    bench_mqtt_start();
}

void esp32b_loop_once(void)
{
    link_step(&s_station);
    led_update();
    bonus_sleep_check(&s_station, link_is_online(), now_ms());
}

#ifndef ARDUINO
void app_main(void)
{
    esp32b_init();
    for (;;) {
        esp32b_loop_once();
    }
}
#endif

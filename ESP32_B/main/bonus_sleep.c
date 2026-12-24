#include <stdio.h>
#include <string.h>

#include "driver/gpio.h"
#include "esp_attr.h"
#include "esp_sleep.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "bonus_ota.h"
#include "bonus_relay.h"
#include "bonus_sleep.h"
#include "config.h"
#include "link.h"

#define FAULT_BUTTON_GPIO 0             /* DevKit BOOT button: hold >1.5s to simulate sensor fault */

enum {
    REASON_POWER_ON = 0,
    REASON_NET_DROP = 1,
    REASON_INACTIVITY = 2,
    REASON_SENSOR_FAULT = 3
};

RTC_DATA_ATTR static uint32_t s_wake_count = 0;
RTC_DATA_ATTR static uint32_t s_prev_reason = REASON_POWER_ON;

static uint32_t s_last_activity_ms = 0;
static uint32_t s_last_online_ms = 0;
static uint32_t s_btn_low_since_ms = 0;
static bool     s_btn_was_low = false;

static const char *reason_name(uint32_t r)
{
    switch (r) {
    case REASON_NET_DROP:     return "network_drop";
    case REASON_INACTIVITY:   return "inactivity";
    case REASON_SENSOR_FAULT: return "sensor_fault";
    default:                  return "power_on";
    }
}

static uint32_t reason_code(const char *reason)
{
    if (reason == NULL) return REASON_SENSOR_FAULT;
    if (strcmp(reason, "network_drop") == 0) return REASON_NET_DROP;
    if (strcmp(reason, "inactivity") == 0)   return REASON_INACTIVITY;
    return REASON_SENSOR_FAULT;
}

void bonus_sleep_init(void)
{
    esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
    uint32_t now = now_ms();

    s_last_activity_ms = now;
    s_last_online_ms = now;

    /* Configure BOOT button (GPIO0) as active-low sensor-fault test trigger */
    gpio_config_t io = {
        .pin_bit_mask = (1ULL << FAULT_BUTTON_GPIO),
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    gpio_config(&io);

    if (cause == ESP_SLEEP_WAKEUP_TIMER) {
        s_wake_count++;
        net_say("[SLEEP] Wake #%lu from Deep Sleep (cause=TIMER, prev_reason=%s) - resuming operations",
                (unsigned long)s_wake_count, reason_name(s_prev_reason));
    } else {
        net_say("[SLEEP] Fresh boot (wake_count=%lu, idle_timeout=%lu ms, net_drop=%lu ms)",
                (unsigned long)s_wake_count, (unsigned long)SLEEP_IDLE_MS, (unsigned long)SLEEP_NET_DROP_MS);
    }
}

uint32_t bonus_sleep_wake_count(void)
{
    return s_wake_count;
}

void bonus_sleep_note_activity(uint32_t now)
{
    s_last_activity_ms = now;
}

void bonus_sleep_note_online(uint32_t now)
{
    s_last_online_ms = now;
}

static void enter_deep_sleep(const char *reason, uint32_t sleep_s)
{
    char msg[128];

    if (sleep_s < 2) sleep_s = 2;
    if (sleep_s > 300) sleep_s = 300;

    s_prev_reason = reason_code(reason);
    snprintf(msg, sizeof(msg), "{\"type\":\"SLEEP\",\"reason\":\"%s\",\"wake_s\":%lu,\"wake_count\":%lu}",
             reason, (unsigned long)sleep_s, (unsigned long)s_wake_count);
    link_send_bonus_json(msg);

    net_say("[SLEEP] Entering Deep Sleep for %lu s (reason=%s) to conserve power and prevent flooding",
            (unsigned long)sleep_s, reason);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(250));     /* let Gateway receive SLEEP notification & flush UART */

    gpio_set_level((gpio_num_t)2, 0);   /* LED off in sleep */
    bonus_relay_stop();
    esp_wifi_disconnect();
    esp_wifi_stop();

    esp_sleep_enable_timer_wakeup((uint64_t)sleep_s * 1000000ULL);
    esp_deep_sleep_start();
}

void bonus_sleep_trigger(const char *reason, uint32_t sleep_s)
{
    if (bonus_ota_in_progress()) {
        net_say("[SLEEP] Ignored sleep trigger while OTA is in progress");
        return;
    }
    enter_deep_sleep(reason ? reason : "sensor_fault", sleep_s > 0 ? sleep_s : SLEEP_WAKE_SECONDS);
}

void bonus_sleep_check(const station_t *st, bool online, uint32_t now)
{
#if BONUS_SLEEP_ENABLE
    if (bonus_ota_in_progress()) {
        return;
    }

    /* Trigger 3 (hardware): BOOT button GPIO0 held low >= 1500 ms simulates sensor failure */
    if (gpio_get_level((gpio_num_t)FAULT_BUTTON_GPIO) == 0) {
        if (!s_btn_was_low) {
            s_btn_was_low = true;
            s_btn_low_since_ms = now;
        } else if ((uint32_t)(now - s_btn_low_since_ms) >= 1500u) {
            enter_deep_sleep("sensor_fault", SLEEP_WAKE_SECONDS);
        }
    } else {
        s_btn_was_low = false;
    }

    /* Trigger 1: Network / Gateway drop timeout -> Deep Sleep instead of flooding reconnects */
    if (!online) {
        if ((uint32_t)(now - s_last_online_ms) >= (uint32_t)SLEEP_NET_DROP_MS) {
            enter_deep_sleep("network_drop", SLEEP_WAKE_SECONDS);
        }
        return;
    }

    s_last_online_ms = now;

    /* Trigger 2: Prolonged inactivity while idle (never interrupt active inspection) */
    if (station_state(st) == STATION_IDLE &&
        SLEEP_IDLE_MS > 0 &&
        (uint32_t)(now - s_last_activity_ms) >= (uint32_t)SLEEP_IDLE_MS) {
        enter_deep_sleep("inactivity", SLEEP_WAKE_SECONDS);
    }
#else
    (void)st;
    (void)online;
    (void)now;
#endif
}

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/sha256.h"

#include "bonus_ota.h"
#include "config.h"
#include "link.h"

typedef struct {
    char url[256];
    char version[32];
    char expected_sha256[65];
} ota_req_t;

static volatile bool s_ota_running = false;
static bool s_app_validated = false;

static void send_ota_status(const char *status, const char *version, const char *detail)
{
    char msg[240];

    snprintf(msg, sizeof(msg),
             "{\"type\":\"OTA_STATUS\",\"status\":\"%s\",\"version\":\"%s\",\"detail\":\"%s\"}",
             status, version ? version : "", detail ? detail : "");
    link_send_bonus_json(msg);
    net_say("[OTA] status=%s version=%s detail=%s", status, version ? version : "", detail ? detail : "");
}

void bonus_ota_init(void)
{
    const esp_partition_t *running = esp_ota_get_running_partition();

    if (running != NULL) {
        net_say("[OTA] Running fw=%s from partition \"%s\" (offset=0x%lx, size=%lu KB)",
                FW_VERSION, running->label, (unsigned long)running->address, (unsigned long)(running->size / 1024));
    }
}

void bonus_ota_mark_valid(void)
{
    if (s_app_validated) {
        return;
    }
    s_app_validated = true;
    esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
    if (err == ESP_OK) {
        net_say("[OTA] Firmware %s verified healthy (rollback cancelled)", FW_VERSION);
    }
}

bool bonus_ota_in_progress(void)
{
    return s_ota_running;
}

static void sha256_to_hex(const uint8_t digest[32], char out[65])
{
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 32; i++) {
        out[2 * i]     = hex[(digest[i] >> 4) & 0x0F];
        out[2 * i + 1] = hex[digest[i] & 0x0F];
    }
    out[64] = '\0';
}

static bool hex_equal_ci(const char *a, const char *b)
{
    for (int i = 0; i < 64; i++) {
        if (tolower((unsigned char)a[i]) != tolower((unsigned char)b[i])) {
            return false;
        }
    }
    return true;
}

static void ota_task(void *arg)
{
    ota_req_t *req = (ota_req_t *)arg;
    esp_http_client_handle_t http = NULL;
    esp_ota_handle_t ota_handle = 0;
    bool ota_started = false;
    uint8_t *buf = (uint8_t *)malloc(4096);
    mbedtls_sha256_context sha;
    const esp_partition_t *update_part = esp_ota_get_next_update_partition(NULL);

    if (buf == NULL || update_part == NULL) {
        send_ota_status("error", req->version, "no memory or no OTA partition");
        goto cleanup;
    }

    send_ota_status("downloading", req->version, update_part->label);

    esp_http_client_config_t cfg = {
        .url = req->url,
        .timeout_ms = 15000,
        .buffer_size = 4096,
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    http = esp_http_client_init(&cfg);
    if (http == NULL) {
        send_ota_status("error", req->version, "http client init failed");
        goto cleanup;
    }

    esp_err_t err = esp_http_client_open(http, 0);
    if (err != ESP_OK) {
        send_ota_status("error", req->version, esp_err_to_name(err));
        goto cleanup;
    }

    int content_len = (int)esp_http_client_fetch_headers(http);
    int status_code = esp_http_client_get_status_code(http);
    if (status_code != 200) {
        char d[48];
        snprintf(d, sizeof(d), "HTTP %d", status_code);
        send_ota_status("error", req->version, d);
        goto cleanup;
    }

    err = esp_ota_begin(update_part, OTA_WITH_SEQUENTIAL_WRITES, &ota_handle);
    if (err != ESP_OK) {
        send_ota_status("error", req->version, esp_err_to_name(err));
        goto cleanup;
    }
    ota_started = true;

    mbedtls_sha256_init(&sha);
    mbedtls_sha256_starts(&sha, 0);

    size_t total = 0;
    size_t next_log = 131072;
    for (;;) {
        int n = esp_http_client_read(http, (char *)buf, 4096);
        if (n < 0) {
            mbedtls_sha256_free(&sha);
            send_ota_status("error", req->version, "read error");
            goto cleanup;
        }
        if (n == 0) {
            break;
        }
        err = esp_ota_write(ota_handle, buf, (size_t)n);
        if (err != ESP_OK) {
            mbedtls_sha256_free(&sha);
            send_ota_status("error", req->version, esp_err_to_name(err));
            goto cleanup;
        }
        mbedtls_sha256_update(&sha, buf, (size_t)n);
        total += (size_t)n;
        if (total >= next_log) {
            net_say("[OTA] Written %lu KB%s", (unsigned long)(total / 1024),
                    content_len > 0 ? "" : " (chunked)");
            next_log += 131072;
        }
    }

    uint8_t digest[32];
    char hex[65];
    mbedtls_sha256_finish(&sha, digest);
    mbedtls_sha256_free(&sha);
    sha256_to_hex(digest, hex);

    if (total < 4096) {
        send_ota_status("error", req->version, "firmware image too small");
        goto cleanup;
    }
    if (strlen(req->expected_sha256) == 64 && !hex_equal_ci(hex, req->expected_sha256)) {
        send_ota_status("error", req->version, "sha256 mismatch");
        goto cleanup;
    }

    err = esp_ota_end(ota_handle);
    ota_started = false;
    if (err != ESP_OK) {
        send_ota_status("error", req->version, esp_err_to_name(err));
        goto cleanup;
    }

    err = esp_ota_set_boot_partition(update_part);
    if (err != ESP_OK) {
        send_ota_status("error", req->version, esp_err_to_name(err));
        goto cleanup;
    }

    char detail[64];
    snprintf(detail, sizeof(detail), "flashed %lu KB to %s", (unsigned long)(total / 1024), update_part->label);
    send_ota_status("rebooting", req->version, detail);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(400));
    esp_restart();

cleanup:
    if (ota_started) {
        esp_ota_abort(ota_handle);
    }
    if (http != NULL) {
        esp_http_client_close(http);
        esp_http_client_cleanup(http);
    }
    free(buf);
    free(req);
    s_ota_running = false;
    vTaskDelete(NULL);
}

void bonus_ota_start(const char *url, const char *version, const char *expected_sha256)
{
    if (s_ota_running) {
        send_ota_status("busy", version, "OTA already running");
        return;
    }
    if (url == NULL || url[0] == '\0') {
        send_ota_status("error", version, "missing url");
        return;
    }
    ota_req_t *req = (ota_req_t *)calloc(1, sizeof(ota_req_t));
    if (req == NULL) {
        send_ota_status("error", version, "out of memory");
        return;
    }
    snprintf(req->url, sizeof(req->url), "%s", url);
    snprintf(req->version, sizeof(req->version), "%s", version ? version : "ota");
    if (expected_sha256 != NULL) {
        snprintf(req->expected_sha256, sizeof(req->expected_sha256), "%s", expected_sha256);
    }
    s_ota_running = true;
    if (xTaskCreate(ota_task, "bonus_ota", 8192, req, 5, NULL) != pdPASS) {
        free(req);
        s_ota_running = false;
        send_ota_status("error", version, "failed to create OTA task");
    }
}

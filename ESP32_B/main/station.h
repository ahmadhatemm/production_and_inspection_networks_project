#ifndef STATION_H
#define STATION_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "config.h"

/* The inspection station: what ESP32 B does with each message from the gateway.
 *
 *   CONFIG    -> check N, K and inspect_time_ms, answer ACK, use them, answer CONFIG_DONE
 *   JOB_REQ   -> answer ACK, wait inspect_time_ms, then answer JOB_RESULT with the verdict:
 *                FAIL when (part_id + K) mod N == 0, otherwise PASS
 *   ACK       -> our CONFIG_DONE or JOB_RESULT has arrived, stop repeating it
 *   HEARTBEAT -> sent every second, expected every second
 *
 * There is no Wi-Fi or ESP-IDF code here, so the same file is also tested on a PC. */

typedef enum {
    STATION_DISCONNECTED = 0,
    STATION_IDLE,
    STATION_INSPECTING
} station_state_t;

/* Sends one message (JSON text without the length prefix). */
typedef void (*station_tx_fn)(const uint8_t *body, size_t len, void *ctx);

/* Prints one log line. tag is "TX", "RX" or "EVT" (what the station decided). */
typedef void (*station_log_fn)(const char *tag, const char *text, size_t len, void *ctx);

typedef enum {JOB_RUNNING, JOB_DONE, JOB_ABANDONED} job_state_t;

/* The last jobs and commands are remembered, so a repeated ID is never executed twice. */
typedef struct {
    bool        used;
    uint32_t    job_id;
    uint32_t    part_id;
    uint32_t    n, k;               /* the rule when the job was accepted */
    job_state_t state;
} job_record_t;

typedef struct {
    bool     used;
    uint32_t cmd_id;
    uint32_t n, k, inspect_ms;
} cfg_record_t;

/* A JOB_RESULT or CONFIG_DONE that is waiting for the gateway's ACK. */
typedef struct {
    bool        used;
    const char *type;
    uint32_t    id;                 /* job_id or cmd_id */
    int         tries;
    uint32_t    deadline_ms;
    char        text[STATION_MSG_MAX];
} outbox_t;

typedef struct {
    station_tx_fn  tx;
    station_log_fn log;
    void          *ctx;

    bool     link_up;
    bool     drop_request;          /* the gateway is silent: the connection must be closed */
    uint32_t last_rx_ms;
    uint32_t next_hb_ms;
    uint32_t hb_seq;

    bool     configured;            /* N, K and the time come from the gateway, never from the code */
    uint32_t n, k, inspect_ms;

    job_record_t *job;              /* the job in progress, or NULL */
    uint32_t      job_deadline_ms;

    job_record_t jobs[STATION_HISTORY];
    cfg_record_t cfgs[STATION_HISTORY];
    unsigned     jobs_next, cfgs_next;
    outbox_t     out[STATION_OUTBOX];
} station_t;

void station_init(station_t *s, station_tx_fn tx, station_log_fn log, void *ctx);
void station_on_connect(station_t *s, uint32_t now_ms);         /* TCP is up: says HELLO         */
void station_on_disconnect(station_t *s);                       /* TCP is gone: gives up its job */
void station_on_message(station_t *s, const uint8_t *body, size_t len, uint32_t now_ms);
void station_tick(station_t *s, uint32_t now_ms);               /* call every few milliseconds   */
station_state_t station_state(const station_t *s);

/* The inspection rule: true = FAIL. */
bool station_verdict_fail(uint32_t part_id, uint32_t n, uint32_t k);

#endif

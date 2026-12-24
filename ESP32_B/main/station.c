#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "cJSON.h"

#include "station.h"

#define UL(x) ((unsigned long)(x))

/* Correct even when the millisecond counter wraps around after 49 days. */
static bool time_reached(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

/* The inspection rule. 64-bit, because part_id + K can be larger than 32 bits. */
bool station_verdict_fail(uint32_t part_id, uint32_t n, uint32_t k)
{
    return ((uint64_t)part_id + k) % n == 0;
}

/* ---- log and send ----------------------------------------------------- */

static void evt(station_t *s, const char *fmt, ...) __attribute__((format(printf, 2, 3)));

static void evt(station_t *s, const char *fmt, ...)
{
    char line[160];
    va_list args;

    va_start(args, fmt);
    vsnprintf(line, sizeof(line), fmt, args);
    va_end(args);
    s->log("EVT", line, strlen(line), s->ctx);
}

static void send_text(station_t *s, const char *text)
{
    if (s->link_up) {
        s->log("TX", text, strlen(text), s->ctx);
        s->tx((const uint8_t *)text, strlen(text), s->ctx);
    }
}

/* reason == NULL: accepted. Otherwise rejected, with that reason. */
static void send_ack(station_t *s, const char *ref, const char *id_name, uint32_t id, const char *reason)
{
    char text[STATION_MSG_MAX];

    if (reason == NULL) {
        snprintf(text, sizeof(text), "{\"type\":\"ACK\",\"ref\":\"%s\",\"%s\":%lu,\"status\":\"accepted\"}",
                 ref, id_name, UL(id));
    } else {
        snprintf(text, sizeof(text), "{\"type\":\"ACK\",\"ref\":\"%s\",\"%s\":%lu,\"status\":\"rejected\",\"reason\":\"%s\"}",
                 ref, id_name, UL(id), reason);
    }
    evt(s, "%s %s=%lu stage=%s", ref, id_name, UL(id), reason ? reason : "accepted");
    send_text(s, text);
}

/* ---- outbox: messages that are repeated until the gateway acknowledges them ---- */

static outbox_t *find_out(station_t *s, const char *type, uint32_t id)
{
    for (int i = 0; i < STATION_OUTBOX; i++) {
        if (s->out[i].used && s->out[i].id == id && strcmp(s->out[i].type, type) == 0) {
            return &s->out[i];
        }
    }
    return NULL;
}

static void send_until_acked(station_t *s, const char *type, uint32_t id, const char *text, uint32_t now)
{
    outbox_t *slot = &s->out[0];

    if (find_out(s, type, id) != NULL) {
        return;                                 /* it is already being repeated */
    }
    for (int i = 0; i < STATION_OUTBOX; i++) {
        if (!s->out[i].used) {
            slot = &s->out[i];
            break;
        }
    }
    slot->used = true;
    slot->type = type;
    slot->id = id;
    slot->tries = 1;
    slot->deadline_ms = now + STATION_ACK_TIMEOUT_MS;
    snprintf(slot->text, sizeof(slot->text), "%s", text);
    send_text(s, slot->text);
}

static void repeat_unacked(station_t *s, uint32_t now)
{
    for (int i = 0; i < STATION_OUTBOX; i++) {
        outbox_t *slot = &s->out[i];

        if (!slot->used || !time_reached(now, slot->deadline_ms)) {
            continue;
        }
        if (slot->tries == STATION_MAX_TRIES) {
            evt(s, "%s id=%lu stage=failed: no ACK after %d tries", slot->type, UL(slot->id), slot->tries);
            slot->used = false;
            continue;
        }
        slot->tries++;
        slot->deadline_ms = now + STATION_ACK_TIMEOUT_MS;
        evt(s, "%s id=%lu: no ACK, try %d of %d (same bytes)", slot->type, UL(slot->id), slot->tries, STATION_MAX_TRIES);
        send_text(s, slot->text);
    }
}

/* ---- connection ------------------------------------------------------- */

void station_init(station_t *s, station_tx_fn tx, station_log_fn log, void *ctx)
{
    memset(s, 0, sizeof(*s));
    s->tx = tx;
    s->log = log;
    s->ctx = ctx;
}

void station_on_connect(station_t *s, uint32_t now)
{
    s->link_up = true;
    s->drop_request = false;
    s->last_rx_ms = now;
    s->next_hb_ms = now;
    evt(s, "link up");
    send_text(s, "{\"type\":\"HELLO\",\"device\":\"" DEVICE_NAME "\",\"fw\":\"" FW_VERSION "\"}");
}

/* The safe state: a job that was running is given up and never reported late. */
void station_on_disconnect(station_t *s)
{
    if (!s->link_up) {
        return;
    }
    s->link_up = false;
    if (s->job != NULL) {
        evt(s, "job_id=%lu stage=abandoned (link lost)", UL(s->job->job_id));
        s->job->state = JOB_ABANDONED;
        s->job = NULL;
    }
    for (int i = 0; i < STATION_OUTBOX; i++) {
        s->out[i].used = false;
    }
    evt(s, "link down");
}

station_state_t station_state(const station_t *s)
{
    if (!s->link_up) {
        return STATION_DISCONNECTED;
    }
    return s->job != NULL ? STATION_INSPECTING : STATION_IDLE;
}

/* ---- reading JSON fields ---------------------------------------------- */

/* False if the field is missing or is not a whole number. */
static bool get_int(const cJSON *msg, const char *key, int64_t *out)
{
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(msg, key);

    if (!cJSON_IsNumber(item) || item->valuedouble < -1e15 || item->valuedouble > 1e15) {
        return false;
    }
    *out = (int64_t)item->valuedouble;
    return (double)*out == item->valuedouble;
}

/* An ID is a whole number from 0 to 4294967295. */
static bool get_id(const cJSON *msg, const char *key, uint32_t *out)
{
    int64_t value;

    if (!get_int(msg, key, &value) || value < 0 || value > UINT32_MAX) {
        return false;
    }
    *out = (uint32_t)value;
    return true;
}

/* The text of a field, or "" if it is missing or not a string. */
static const char *get_text(const cJSON *msg, const char *key)
{
    const char *text = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(msg, key));

    return text != NULL ? text : "";
}

/* ---- CONFIG ----------------------------------------------------------- */

static void send_config_done(station_t *s, const cfg_record_t *c, uint32_t now)
{
    char text[STATION_MSG_MAX];

    snprintf(text, sizeof(text), "{\"type\":\"CONFIG_DONE\",\"cmd_id\":%lu,\"N\":%lu,\"K\":%lu,\"inspect_time_ms\":%lu}",
             UL(c->cmd_id), UL(c->n), UL(c->k), UL(c->inspect_ms));
    send_until_acked(s, "CONFIG_DONE", c->cmd_id, text, now);
}

static void on_config(station_t *s, const cJSON *msg, uint32_t now)
{
    uint32_t cmd_id;
    int64_t n, k, ms;
    cfg_record_t *c;

    if (!get_id(msg, "cmd_id", &cmd_id)) {
        evt(s, "CONFIG without a valid cmd_id: ignored");
        return;
    }
    for (int i = 0; i < STATION_HISTORY; i++) {
        if (s->cfgs[i].used && s->cfgs[i].cmd_id == cmd_id) {   /* a repeat: answer again, do not apply again */
            send_ack(s, "CONFIG", "cmd_id", cmd_id, NULL);
            send_config_done(s, &s->cfgs[i], now);
            return;
        }
    }
    if (!get_int(msg, "N", &n) || !get_int(msg, "K", &k) || !get_int(msg, "inspect_time_ms", &ms)) {
        send_ack(s, "CONFIG", "cmd_id", cmd_id, "malformed");
        return;
    }
    if (n < 1 || n > UINT32_MAX || k < 0 || k > UINT32_MAX || ms < STATION_INSPECT_MIN_MS || ms > STATION_INSPECT_MAX_MS) {
        send_ack(s, "CONFIG", "cmd_id", cmd_id, "out_of_range");
        return;
    }

    s->configured = true;
    s->n = (uint32_t)n;
    s->k = (uint32_t)k;
    s->inspect_ms = (uint32_t)ms;
    c = &s->cfgs[s->cfgs_next++ % STATION_HISTORY];             /* overwrites the oldest */
    *c = (cfg_record_t){.used = true, .cmd_id = cmd_id, .n = s->n, .k = s->k, .inspect_ms = s->inspect_ms};
    send_ack(s, "CONFIG", "cmd_id", cmd_id, NULL);
    send_config_done(s, c, now);
}

/* ---- JOB_REQ ---------------------------------------------------------- */

static void send_result(station_t *s, const job_record_t *j, uint32_t now)
{
    char text[STATION_MSG_MAX];

    snprintf(text, sizeof(text), "{\"type\":\"JOB_RESULT\",\"job_id\":%lu,\"part_id\":%lu,\"verdict\":\"%s\",\"N\":%lu,\"K\":%lu}",
             UL(j->job_id), UL(j->part_id), station_verdict_fail(j->part_id, j->n, j->k) ? "FAIL" : "PASS", UL(j->n), UL(j->k));
    send_until_acked(s, "JOB_RESULT", j->job_id, text, now);
}

/* Why a job cannot be accepted, or NULL if it can. old is the earlier job with the same ID, if any. */
static const char *reject_reason(const station_t *s, const job_record_t *old, uint32_t part_id)
{
    if (old != NULL) {
        if (old->part_id != part_id) {
            return "id_conflict";
        }
        return old->state == JOB_ABANDONED ? "abandoned" : NULL;
    }
    if (!s->configured) {
        return "not_configured";
    }
    return s->job != NULL ? "busy" : NULL;                      /* one job at a time */
}

static void on_job_req(station_t *s, const cJSON *msg, uint32_t now)
{
    uint32_t job_id, part_id;
    job_record_t *old = NULL;
    const char *reason;

    if (!get_id(msg, "job_id", &job_id)) {
        evt(s, "JOB_REQ without a valid job_id: ignored");
        return;
    }
    for (int i = 0; i < STATION_HISTORY; i++) {
        if (s->jobs[i].used && s->jobs[i].job_id == job_id) {
            old = &s->jobs[i];
        }
    }
    reason = get_id(msg, "part_id", &part_id) ? reject_reason(s, old, part_id) : "malformed";
    send_ack(s, "JOB_REQ", "job_id", job_id, reason);
    if (reason != NULL) {
        return;
    }
    if (old != NULL) {                                          /* a repeat: never inspect twice */
        if (old->state == JOB_DONE) {
            send_result(s, old, now);
        }
        return;
    }
    s->job = &s->jobs[s->jobs_next++ % STATION_HISTORY];        /* overwrites the oldest */
    *s->job = (job_record_t){.used = true, .job_id = job_id, .part_id = part_id, .n = s->n, .k = s->k, .state = JOB_RUNNING};
    s->job_deadline_ms = now + s->inspect_ms;
}

/* ---- ACK -------------------------------------------------------------- */

static void on_ack(station_t *s, const cJSON *msg)
{
    const char *ref = get_text(msg, "ref");
    const char *status = get_text(msg, "status");
    uint32_t id;
    outbox_t *slot = NULL;

    if (get_id(msg, strcmp(ref, "JOB_RESULT") == 0 ? "job_id" : "cmd_id", &id)) {
        slot = find_out(s, ref, id);
    }
    if (slot == NULL || (strcmp(status, "accepted") != 0 && strcmp(status, "rejected") != 0)) {
        evt(s, "ACK for %.20s: nothing is waiting for it", ref);
        return;
    }
    slot->used = false;
    evt(s, "%s id=%lu acknowledged (%s)", ref, UL(id), status);
}

/* ---- input and time --------------------------------------------------- */

void station_on_message(station_t *s, const uint8_t *body, size_t len, uint32_t now)
{
    cJSON *msg;
    const char *type;

    if (!s->link_up) {
        return;
    }
    s->log("RX", (const char *)body, len, s->ctx);
    msg = cJSON_ParseWithLength((const char *)body, len);       /* NULL if it is not JSON */
    type = get_text(msg, "type");
    if (type[0] == '\0') {
        evt(s, "not a JSON object with a \"type\": ignored");
        cJSON_Delete(msg);
        return;
    }
    s->last_rx_ms = now;                                        /* any valid message proves the gateway is alive */
    if (strcmp(type, "CONFIG") == 0) {
        on_config(s, msg, now);
    } else if (strcmp(type, "JOB_REQ") == 0) {
        on_job_req(s, msg, now);
    } else if (strcmp(type, "ACK") == 0) {
        on_ack(s, msg);
    } else if (strcmp(type, "HEARTBEAT") != 0) {
        evt(s, "unexpected message type %.20s: ignored", type);
    }
    cJSON_Delete(msg);
}

void station_tick(station_t *s, uint32_t now)
{
    if (!s->link_up) {
        return;
    }
    if (time_reached(now, s->last_rx_ms + STATION_LINK_TIMEOUT_MS)) {
        evt(s, "nothing from the gateway for %d ms", STATION_LINK_TIMEOUT_MS);
        station_on_disconnect(s);
        s->drop_request = true;                                 /* link.c closes the socket */
        return;
    }
    if (time_reached(now, s->next_hb_ms)) {
        char text[STATION_MSG_MAX];

        snprintf(text, sizeof(text), "{\"type\":\"HEARTBEAT\",\"seq\":%lu}", UL(s->hb_seq++));
        send_text(s, text);
        s->next_hb_ms = now + STATION_HEARTBEAT_MS;
    }
    if (s->job != NULL && time_reached(now, s->job_deadline_ms)) {      /* the inspection is finished */
        job_record_t *j = s->job;

        s->job = NULL;
        j->state = JOB_DONE;
        evt(s, "job_id=%lu part_id=%lu stage=completed", UL(j->job_id), UL(j->part_id));
        send_result(s, j, now);
    }
    repeat_unacked(s, now);
}

#ifndef LINK_H
#define LINK_H

#include <stdbool.h>
#include <stdint.h>

#include "station.h"

/* The link to the gateway (production mode + bonuses).
 * Supports direct LAN TCP :5000 (with optional AES-256-GCM encryption) and
 * automatic cross-network Cloud Relay fallback over MQTTS TLS + AES-256-GCM. */

void link_init(station_t *st, const char *ip, uint16_t port);
void link_step(station_t *st);

/* Send a bonus JSON status message (OTA_STATUS, SLEEP) over the active encrypted link. */
void link_send_bonus_json(const char *json);

/* True while connected to the gateway via LAN TCP or Cloud Relay. */
bool link_is_online(void);

/* Provided by main.c on the board and by sim_b.c on a PC. */
uint32_t now_ms(void);
bool net_ready(void);                   /* is Wi-Fi up? */
void net_say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

#endif

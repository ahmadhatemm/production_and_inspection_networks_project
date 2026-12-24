#ifndef LINK_H
#define LINK_H

#include <stdbool.h>
#include <stdint.h>

#include "station.h"

/* The TCP connection to the gateway (production mode). ESP32 B is the client.
 *
 * TCP is a stream of bytes without message borders, so every message starts with
 * its length: 4 bytes, big-endian. Then come that many bytes of JSON, at most 1024. */

/* ip and port are the gateway's. */
void link_init(station_t *st, const char *ip, uint16_t port);

/* One pass: connect if needed, pass received messages to the station, run its timers.
 * Takes about LINK_POLL_MS. Call it forever. */
void link_step(station_t *st);

/* These three are provided by main.c on the board and by sim_b.c on a PC. */
uint32_t now_ms(void);
bool net_ready(void);                   /* is Wi-Fi up? */
void net_say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

#endif

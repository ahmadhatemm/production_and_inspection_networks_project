#ifndef BONUS_RELAY_H
#define BONUS_RELAY_H

/* Bonus 2: Cross-network Cloud Relay (Hotspot A <-> Hotspot B) over MQTTS (TLS :8883)
 * with AES-256-GCM end-to-end payload encryption. */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

void bonus_relay_start(void);
void bonus_relay_stop(void);
bool bonus_relay_connected(void);
bool bonus_relay_send(const uint8_t *plain, size_t len);
bool bonus_relay_poll(uint8_t *out, size_t out_cap, size_t *out_len);

#endif

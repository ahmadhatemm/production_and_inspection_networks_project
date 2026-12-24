#ifndef BONUS_SLEEP_H
#define BONUS_SLEEP_H

/* Bonus 1: Automatic Idle / Deep Sleep Mode on sensor failure, network drop,
 * or prolonged inactivity, with safe timer wake-up and resumption. */

#include <stdbool.h>
#include <stdint.h>

#include "station.h"

void     bonus_sleep_init(void);
uint32_t bonus_sleep_wake_count(void);
void     bonus_sleep_note_activity(uint32_t now);
void     bonus_sleep_note_online(uint32_t now);
void     bonus_sleep_trigger(const char *reason, uint32_t sleep_s);
void     bonus_sleep_check(const station_t *st, bool online, uint32_t now);

#endif

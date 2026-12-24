#ifndef BONUS_OTA_H
#define BONUS_OTA_H

/* Bonus 4: Over-The-Air (OTA) Wireless Firmware Updates with SHA-256 verification
 * and automatic rollback protection. */

#include <stdbool.h>

void bonus_ota_init(void);
void bonus_ota_mark_valid(void);
bool bonus_ota_in_progress(void);
void bonus_ota_start(const char *url, const char *version, const char *expected_sha256);

#endif

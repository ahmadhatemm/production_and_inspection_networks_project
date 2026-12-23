#ifndef BENCH_ECHO_H
#define BENCH_ECHO_H
#include <stddef.h>
#include <stdint.h>

/* Experimental Milestone 2 ATR benchmark handler for ESP32 B.
 * Input/output are the raw ATR record bytes (transport framing is external).
 * Returns record length on valid request, or 0 for invalid/unsupported input. */
size_t bench_echo_record(const uint8_t *in, size_t in_len, uint8_t *out, size_t out_cap);
#endif

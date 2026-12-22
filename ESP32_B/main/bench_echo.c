#include "bench_echo.h"

#define ATR_HEADER 8u
#define ATR_CRC 2u
#define ATR_MAX_PAYLOAD 128u

static uint16_t crc16_ccitt_false(const uint8_t *p, size_t n)
{
    uint16_t crc = 0xffffu;
    for (size_t i = 0; i < n; ++i) {
        crc ^= (uint16_t)p[i] << 8;
        for (unsigned b = 0; b < 8; ++b)
            crc = (crc & 0x8000u) ? (uint16_t)((crc << 1) ^ 0x1021u) : (uint16_t)(crc << 1);
    }
    return crc;
}

size_t bench_echo_record(const uint8_t *in, size_t in_len, uint8_t *out, size_t out_cap)
{
    if (!in || !out || in_len < ATR_HEADER + ATR_CRC) return 0;
    uint16_t test_id = (uint16_t)(((uint16_t)in[0] << 8) | in[1]);
    uint32_t seq = ((uint32_t)in[2] << 24) | ((uint32_t)in[3] << 16) |
                   ((uint32_t)in[4] << 8) | in[5];
    uint16_t len = (uint16_t)(((uint16_t)in[6] << 8) | in[7]);
    size_t total = ATR_HEADER + (size_t)len + ATR_CRC;
    if (test_id == 0 || (len != 16 && len != 64 && len != 128) ||
        total != in_len || total > out_cap) return 0;
    uint16_t got = (uint16_t)(((uint16_t)in[in_len - 2] << 8) | in[in_len - 1]);
    if (crc16_ccitt_false(in, in_len - ATR_CRC) != got) return 0;
    for (uint16_t i = 0; i < len; ++i)
        if (in[ATR_HEADER + i] != (uint8_t)(seq + i)) return 0;
    for (size_t i = 0; i < in_len; ++i) out[i] = in[i];
    return in_len;
}

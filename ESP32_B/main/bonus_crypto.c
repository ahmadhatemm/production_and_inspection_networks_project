#include <string.h>

#include "esp_random.h"
#include "mbedtls/gcm.h"

#include "bonus_crypto.h"

static uint8_t s_key[32];
static bool    s_ready = false;

static int hex_val(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

bool bonus_crypto_init(const char *key_hex)
{
    if (key_hex == NULL || strlen(key_hex) < 64) {
        s_ready = false;
        return false;
    }
    for (int i = 0; i < 32; i++) {
        int hi = hex_val(key_hex[2 * i]);
        int lo = hex_val(key_hex[2 * i + 1]);
        if (hi < 0 || lo < 0) {
            s_ready = false;
            return false;
        }
        s_key[i] = (uint8_t)((hi << 4) | lo);
    }
    s_ready = true;
    return true;
}

bool bonus_crypto_ready(void)
{
    return s_ready;
}

size_t bonus_crypto_encrypt(const uint8_t *plain, size_t plain_len, uint8_t *out, size_t out_cap)
{
    static const uint8_t aad[2] = {CRYPTO_MAGIC_0, CRYPTO_MAGIC_1};
    mbedtls_gcm_context gcm;
    uint8_t *nonce;
    uint8_t *cipher;
    uint8_t *tag;
    int rc;

    if (!s_ready || plain == NULL || out == NULL || plain_len + CRYPTO_OVERHEAD > out_cap) {
        return 0;
    }
    out[0] = CRYPTO_MAGIC_0;
    out[1] = CRYPTO_MAGIC_1;
    nonce  = out + 2;
    cipher = out + 2 + CRYPTO_NONCE_LEN;
    tag    = cipher + plain_len;

    esp_fill_random(nonce, CRYPTO_NONCE_LEN);

    mbedtls_gcm_init(&gcm);
    rc = mbedtls_gcm_setkey(&gcm, MBEDTLS_CIPHER_ID_AES, s_key, 256);
    if (rc == 0) {
        rc = mbedtls_gcm_crypt_and_tag(&gcm, MBEDTLS_GCM_ENCRYPT, plain_len,
                                       nonce, CRYPTO_NONCE_LEN,
                                       aad, sizeof(aad),
                                       plain, cipher,
                                       CRYPTO_TAG_LEN, tag);
    }
    mbedtls_gcm_free(&gcm);
    return (rc == 0) ? (plain_len + CRYPTO_OVERHEAD) : 0;
}

size_t bonus_crypto_decrypt(const uint8_t *in, size_t in_len, uint8_t *plain, size_t plain_cap)
{
    static const uint8_t aad[2] = {CRYPTO_MAGIC_0, CRYPTO_MAGIC_1};
    mbedtls_gcm_context gcm;
    size_t plain_len;
    const uint8_t *nonce;
    const uint8_t *cipher;
    const uint8_t *tag;
    int rc;

    if (!s_ready || in == NULL || plain == NULL || in_len < CRYPTO_OVERHEAD) {
        return 0;
    }
    if (in[0] != CRYPTO_MAGIC_0 || in[1] != CRYPTO_MAGIC_1) {
        return 0;
    }
    plain_len = in_len - CRYPTO_OVERHEAD;
    if (plain_len > plain_cap) {
        return 0;
    }
    nonce  = in + 2;
    cipher = in + 2 + CRYPTO_NONCE_LEN;
    tag    = cipher + plain_len;

    mbedtls_gcm_init(&gcm);
    rc = mbedtls_gcm_setkey(&gcm, MBEDTLS_CIPHER_ID_AES, s_key, 256);
    if (rc == 0) {
        rc = mbedtls_gcm_auth_decrypt(&gcm, plain_len,
                                      nonce, CRYPTO_NONCE_LEN,
                                      aad, sizeof(aad),
                                      tag, CRYPTO_TAG_LEN,
                                      cipher, plain);
    }
    mbedtls_gcm_free(&gcm);
    return (rc == 0) ? plain_len : 0;
}

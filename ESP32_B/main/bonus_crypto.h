#ifndef BONUS_CRYPTO_H
#define BONUS_CRYPTO_H

/* Bonus 3: End-to-End AES-256-GCM authenticated payload encryption.
 * Wire format matches gateway/gw/crypto.py:
 *   [0..1]       MAGIC  = 0xAE 0x51 (also GCM AAD)
 *   [2..13]      NONCE  = 12 random bytes (hardware TRNG)
 *   [14..14+N-1] CIPHER = AES-256-GCM ciphertext
 *   [14+N..end]  TAG    = 16-byte authentication tag
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define CRYPTO_MAGIC_0   0xAE
#define CRYPTO_MAGIC_1   0x51
#define CRYPTO_NONCE_LEN 12
#define CRYPTO_TAG_LEN   16
#define CRYPTO_OVERHEAD  (2 + CRYPTO_NONCE_LEN + CRYPTO_TAG_LEN)

bool   bonus_crypto_init(const char *key_hex);
bool   bonus_crypto_ready(void);
size_t bonus_crypto_encrypt(const uint8_t *plain, size_t plain_len, uint8_t *out, size_t out_cap);
size_t bonus_crypto_decrypt(const uint8_t *in, size_t in_len, uint8_t *plain, size_t plain_cap);

#endif

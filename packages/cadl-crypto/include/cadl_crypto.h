/* CADL Official Package: cadl-crypto
 * Portable C99 SHA-256, HMAC-SHA256, ChaCha20, Base64, constant-time eq, and PRNG tokens.
 */
#ifndef CADL_CRYPTO_H
#define CADL_CRYPTO_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

const char *cadl_crypto_sha256_hex(const char *msg);
const char *cadl_crypto_hmac_sha256_hex(const char *key, const char *msg);
const char *cadl_crypto_chacha20_xor_hex(const char *key32, const char *nonce12, uint32_t counter, const char *plaintext);
const char *cadl_crypto_chacha20_dec_hex(const char *key32, const char *nonce12, uint32_t counter, const char *cipher_hex);
const char *cadl_crypto_b64_encode(const char *text);
const char *cadl_crypto_b64_decode(const char *b64);
int32_t     cadl_crypto_const_eq(const char *a, const char *b);
const char *cadl_crypto_random_hex(uint32_t seed, int32_t num_bytes);

#ifdef __cplusplus
}
#endif

#ifndef CADL_CRYPTO_NO_IMPL
#include "../src/cadl_crypto_core.c"
#endif

#endif /* CADL_CRYPTO_H */

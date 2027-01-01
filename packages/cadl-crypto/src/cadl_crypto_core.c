/* cadl-crypto C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static char g_cadl_cr_ring[8][4096];
static int32_t g_cadl_cr_ridx = 0;

static char *cadl_cr_buf(void) {
    char *b = g_cadl_cr_ring[g_cadl_cr_ridx & 7];
    g_cadl_cr_ridx++;
    b[0] = '\0';
    return b;
}

static uint32_t cadl_cr_rotr32(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
static uint32_t cadl_cr_rotl32(uint32_t x, int n) { return (x << n) | (x >> (32 - n)); }

static const uint32_t CADL_SHA256_K[64] = {
    0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
    0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
    0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
    0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
    0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
    0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
    0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
    0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u
};

static void cadl_cr_sha256_block(uint32_t st[8], const uint8_t blk[64]) {
    uint32_t w[64];
    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)blk[i*4] << 24) | ((uint32_t)blk[i*4+1] << 16) |
               ((uint32_t)blk[i*4+2] << 8) | (uint32_t)blk[i*4+3];
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = cadl_cr_rotr32(w[i-15], 7) ^ cadl_cr_rotr32(w[i-15], 18) ^ (w[i-15] >> 3);
        uint32_t s1 = cadl_cr_rotr32(w[i-2], 17) ^ cadl_cr_rotr32(w[i-2], 19) ^ (w[i-2] >> 10);
        w[i] = w[i-16] + s0 + w[i-7] + s1;
    }
    uint32_t a=st[0], b=st[1], c=st[2], d=st[3], e=st[4], f=st[5], g=st[6], h=st[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = cadl_cr_rotr32(e, 6) ^ cadl_cr_rotr32(e, 11) ^ cadl_cr_rotr32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + S1 + ch + CADL_SHA256_K[i] + w[i];
        uint32_t S0 = cadl_cr_rotr32(a, 2) ^ cadl_cr_rotr32(a, 13) ^ cadl_cr_rotr32(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + maj;
        h=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
    }
    st[0]+=a; st[1]+=b; st[2]+=c; st[3]+=d; st[4]+=e; st[5]+=f; st[6]+=g; st[7]+=h;
}

static void cadl_cr_sha256_raw(const uint8_t *data, size_t len, uint8_t out[32]) {
    uint32_t st[8] = {
        0x6a09e667u,0xbb67ae85u,0x3c6ef372u,0xa54ff53au,
        0x510e527fu,0x9b05688cu,0x1f83d9abu,0x5be0cd19u
    };
    size_t i = 0;
    while (i + 64 <= len) { cadl_cr_sha256_block(st, data + i); i += 64; }
    uint8_t tail[128];
    memset(tail, 0, sizeof(tail));
    size_t rem = len - i;
    if (rem > 0) memcpy(tail, data + i, rem);
    tail[rem] = 0x80u;
    size_t total_blk = (rem < 56) ? 64 : 128;
    uint64_t bits = (uint64_t)len * 8u;
    for (int k = 0; k < 8; k++) tail[total_blk - 1 - k] = (uint8_t)(bits >> (k * 8));
    cadl_cr_sha256_block(st, tail);
    if (total_blk == 128) cadl_cr_sha256_block(st, tail + 64);
    for (int k = 0; k < 8; k++) {
        out[k*4]   = (uint8_t)(st[k] >> 24);
        out[k*4+1] = (uint8_t)(st[k] >> 16);
        out[k*4+2] = (uint8_t)(st[k] >> 8);
        out[k*4+3] = (uint8_t)(st[k]);
    }
}

static void cadl_cr_to_hex(const uint8_t *in, size_t n, char *out) {
    static const char hx[] = "0123456789abcdef";
    for (size_t i = 0; i < n; i++) {
        out[i*2]   = hx[(in[i] >> 4) & 0xFu];
        out[i*2+1] = hx[in[i] & 0xFu];
    }
    out[n*2] = '\0';
}

const char *cadl_crypto_sha256_hex(const char *msg) {
    if (!msg) msg = "";
    uint8_t dig[32];
    cadl_cr_sha256_raw((const uint8_t *)msg, strlen(msg), dig);
    char *out = cadl_cr_buf();
    cadl_cr_to_hex(dig, 32, out);
    return out;
}

const char *cadl_crypto_hmac_sha256_hex(const char *key, const char *msg) {
    if (!key) key = "";
    if (!msg) msg = "";
    uint8_t kblk[64];
    memset(kblk, 0, sizeof(kblk));
    size_t klen = strlen(key);
    if (klen > 64) cadl_cr_sha256_raw((const uint8_t *)key, klen, kblk);
    else memcpy(kblk, key, klen);

    uint8_t ipad[64], opad[64];
    for (int i = 0; i < 64; i++) { ipad[i] = kblk[i] ^ 0x36u; opad[i] = kblk[i] ^ 0x5cu; }

    size_t mlen = strlen(msg);
    if (mlen > 1900) mlen = 1900;
    uint8_t inner_in[64 + 1900];
    memcpy(inner_in, ipad, 64);
    memcpy(inner_in + 64, msg, mlen);
    uint8_t inner_dig[32];
    cadl_cr_sha256_raw(inner_in, 64 + mlen, inner_dig);

    uint8_t outer_in[96];
    memcpy(outer_in, opad, 64);
    memcpy(outer_in + 64, inner_dig, 32);
    uint8_t final_dig[32];
    cadl_cr_sha256_raw(outer_in, 96, final_dig);

    char *out = cadl_cr_buf();
    cadl_cr_to_hex(final_dig, 32, out);
    return out;
}

/* RFC 8439 ChaCha20 */
static void cadl_cr_qr(uint32_t *a, uint32_t *b, uint32_t *c, uint32_t *d) {
    *a += *b; *d ^= *a; *d = cadl_cr_rotl32(*d, 16);
    *c += *d; *b ^= *c; *b = cadl_cr_rotl32(*b, 12);
    *a += *b; *d ^= *a; *d = cadl_cr_rotl32(*d, 8);
    *c += *d; *b ^= *c; *b = cadl_cr_rotl32(*b, 7);
}

static uint32_t cadl_cr_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void cadl_cr_chacha_block(const uint8_t key[32], const uint8_t nonce[12], uint32_t ctr, uint8_t out[64]) {
    uint32_t st[16] = {
        0x61707865u, 0x3320646eu, 0x79622d32u, 0x6b206574u,
        cadl_cr_le32(key), cadl_cr_le32(key+4), cadl_cr_le32(key+8), cadl_cr_le32(key+12),
        cadl_cr_le32(key+16), cadl_cr_le32(key+20), cadl_cr_le32(key+24), cadl_cr_le32(key+28),
        ctr, cadl_cr_le32(nonce), cadl_cr_le32(nonce+4), cadl_cr_le32(nonce+8)
    };
    uint32_t x[16];
    memcpy(x, st, sizeof(st));
    for (int i = 0; i < 10; i++) {
        cadl_cr_qr(&x[0],&x[4],&x[8],&x[12]); cadl_cr_qr(&x[1],&x[5],&x[9],&x[13]);
        cadl_cr_qr(&x[2],&x[6],&x[10],&x[14]); cadl_cr_qr(&x[3],&x[7],&x[11],&x[15]);
        cadl_cr_qr(&x[0],&x[5],&x[10],&x[15]); cadl_cr_qr(&x[1],&x[6],&x[11],&x[12]);
        cadl_cr_qr(&x[2],&x[7],&x[8],&x[13]); cadl_cr_qr(&x[3],&x[4],&x[9],&x[14]);
    }
    for (int i = 0; i < 16; i++) {
        uint32_t v = x[i] + st[i];
        out[i*4] = (uint8_t)v; out[i*4+1] = (uint8_t)(v >> 8);
        out[i*4+2] = (uint8_t)(v >> 16); out[i*4+3] = (uint8_t)(v >> 24);
    }
}

static void cadl_cr_pad_key_nonce(const char *k, const char *n, uint8_t kb[32], uint8_t nb[12]) {
    memset(kb, 0, 32); memset(nb, 0, 12);
    if (k) { size_t l = strlen(k); if (l > 32) l = 32; memcpy(kb, k, l); }
    if (n) { size_t l = strlen(n); if (l > 12) l = 12; memcpy(nb, n, l); }
}

const char *cadl_crypto_chacha20_xor_hex(const char *key32, const char *nonce12, uint32_t counter, const char *plaintext) {
    if (!plaintext) plaintext = "";
    uint8_t kb[32], nb[12];
    cadl_cr_pad_key_nonce(key32, nonce12, kb, nb);
    size_t len = strlen(plaintext);
    if (len > 1500) len = 1500;
    uint8_t ct[1500];
    uint8_t ks[64];
    for (size_t i = 0; i < len; i += 64) {
        cadl_cr_chacha_block(kb, nb, counter + (uint32_t)(i / 64), ks);
        size_t chunk = (len - i < 64) ? (len - i) : 64;
        for (size_t j = 0; j < chunk; j++) ct[i + j] = (uint8_t)plaintext[i + j] ^ ks[j];
    }
    char *out = cadl_cr_buf();
    cadl_cr_to_hex(ct, len, out);
    return out;
}

static int cadl_cr_hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return 0;
}

const char *cadl_crypto_chacha20_dec_hex(const char *key32, const char *nonce12, uint32_t counter, const char *cipher_hex) {
    if (!cipher_hex) cipher_hex = "";
    uint8_t kb[32], nb[12];
    cadl_cr_pad_key_nonce(key32, nonce12, kb, nb);
    size_t hlen = strlen(cipher_hex) / 2;
    if (hlen > 1500) hlen = 1500;
    char *out = cadl_cr_buf();
    uint8_t ks[64];
    for (size_t i = 0; i < hlen; i += 64) {
        cadl_cr_chacha_block(kb, nb, counter + (uint32_t)(i / 64), ks);
        size_t chunk = (hlen - i < 64) ? (hlen - i) : 64;
        for (size_t j = 0; j < chunk; j++) {
            uint8_t b = (uint8_t)((cadl_cr_hex_val(cipher_hex[(i+j)*2]) << 4) | cadl_cr_hex_val(cipher_hex[(i+j)*2+1]));
            out[i + j] = (char)(b ^ ks[j]);
        }
    }
    out[hlen] = '\0';
    return out;
}

/* Base64 Encode / Decode */
const char *cadl_crypto_b64_encode(const char *text) {
    static const char tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    if (!text) text = "";
    const uint8_t *in = (const uint8_t *)text;
    size_t len = strlen(text);
    if (len > 2000) len = 2000;
    char *out = cadl_cr_buf();
    size_t o = 0;
    for (size_t i = 0; i < len; i += 3) {
        uint32_t v = ((uint32_t)in[i]) << 16;
        if (i + 1 < len) v |= ((uint32_t)in[i + 1]) << 8;
        if (i + 2 < len) v |= (uint32_t)in[i + 2];
        out[o++] = tbl[(v >> 18) & 63u];
        out[o++] = tbl[(v >> 12) & 63u];
        out[o++] = (i + 1 < len) ? tbl[(v >> 6) & 63u] : '=';
        out[o++] = (i + 2 < len) ? tbl[v & 63u] : '=';
    }
    out[o] = '\0';
    return out;
}

static int cadl_cr_b64_idx(char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

const char *cadl_crypto_b64_decode(const char *b64) {
    if (!b64) b64 = "";
    char *out = cadl_cr_buf();
    size_t len = strlen(b64), o = 0;
    for (size_t i = 0; i + 3 < len && o + 3 < 4090; i += 4) {
        int a = cadl_cr_b64_idx(b64[i]), b = cadl_cr_b64_idx(b64[i+1]);
        int c = cadl_cr_b64_idx(b64[i+2]), d = cadl_cr_b64_idx(b64[i+3]);
        if (a < 0 || b < 0) break;
        out[o++] = (char)((a << 2) | (b >> 4));
        if (c >= 0) out[o++] = (char)(((b & 15) << 4) | (c >> 2));
        if (d >= 0) out[o++] = (char)(((c & 3) << 6) | d);
    }
    out[o] = '\0';
    return out;
}

int32_t cadl_crypto_const_eq(const char *a, const char *b) {
    if (!a || !b) return 0;
    size_t la = strlen(a), lb = strlen(b);
    if (la != lb) return 0;
    uint8_t diff = 0;
    for (size_t i = 0; i < la; i++) diff |= (uint8_t)(a[i] ^ b[i]);
    return diff == 0 ? 1 : 0;
}

const char *cadl_crypto_random_hex(uint32_t seed, int32_t num_bytes) {
    if (num_bytes < 1) num_bytes = 16;
    if (num_bytes > 128) num_bytes = 128;
    uint8_t raw[128];
    uint32_t s = seed ? seed : 0x9E3779B9u;
    for (int32_t i = 0; i < num_bytes; i++) {
        s ^= s << 13; s ^= s >> 17; s ^= s << 5;
        raw[i] = (uint8_t)(s & 0xFFu);
    }
    char *out = cadl_cr_buf();
    cadl_cr_to_hex(raw, (size_t)num_bytes, out);
    return out;
}

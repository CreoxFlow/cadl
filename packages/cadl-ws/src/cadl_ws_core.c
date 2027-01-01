/* cadl-ws C99 implementation (RFC 6455 SHA-1 + Base64 + Frame Codec) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <string.h>

static struct {
    uint8_t wire[4096];
    int32_t wire_len;
    int32_t dec_opcode;
    int32_t dec_masked;
    char    dec_payload[4096];
    char    accept_buf[64];
} g_cadl_ws;

static uint32_t cadl_ws_rotl32(uint32_t x, int n) { return (x << n) | (x >> (32 - n)); }

static void cadl_ws_sha1(const uint8_t *data, size_t len, uint8_t out[20]) {
    uint32_t h0 = 0x67452301u, h1 = 0xEFCDAB89u, h2 = 0x98BADCFEu, h3 = 0x10325476u, h4 = 0xC3D2E1F0u;
    uint8_t buf[256];
    if (len > 180) len = 180;
    memset(buf, 0, sizeof(buf));
    memcpy(buf, data, len);
    buf[len] = 0x80u;
    size_t total = ((len + 9 + 63) / 64) * 64;
    uint64_t bits = (uint64_t)len * 8u;
    for (int k = 0; k < 8; k++) buf[total - 1 - k] = (uint8_t)(bits >> (k * 8));

    for (size_t off = 0; off < total; off += 64) {
        uint32_t w[80];
        for (int i = 0; i < 16; i++) {
            w[i] = ((uint32_t)buf[off+i*4] << 24) | ((uint32_t)buf[off+i*4+1] << 16) |
                   ((uint32_t)buf[off+i*4+2] << 8) | (uint32_t)buf[off+i*4+3];
        }
        for (int i = 16; i < 80; i++) w[i] = cadl_ws_rotl32(w[i-3] ^ w[i-8] ^ w[i-14] ^ w[i-16], 1);
        uint32_t a=h0, b=h1, c=h2, d=h3, e=h4;
        for (int i = 0; i < 80; i++) {
            uint32_t f, k;
            if (i < 20) { f = (b & c) | ((~b) & d); k = 0x5A827999u; }
            else if (i < 40) { f = b ^ c ^ d; k = 0x6ED9EBA1u; }
            else if (i < 60) { f = (b & c) | (b & d) | (c & d); k = 0x8F1BBCDCu; }
            else { f = b ^ c ^ d; k = 0xCA62C1D6u; }
            uint32_t t = cadl_ws_rotl32(a, 5) + f + e + k + w[i];
            e=d; d=c; c=cadl_ws_rotl32(b, 30); b=a; a=t;
        }
        h0+=a; h1+=b; h2+=c; h3+=d; h4+=e;
    }
    uint32_t hs[5] = {h0, h1, h2, h3, h4};
    for (int i = 0; i < 5; i++) {
        out[i*4] = (uint8_t)(hs[i]>>24); out[i*4+1] = (uint8_t)(hs[i]>>16);
        out[i*4+2] = (uint8_t)(hs[i]>>8); out[i*4+3] = (uint8_t)(hs[i]);
    }
}

const char *cadl_ws_accept_key(const char *client_key) {
    static const char guid[] = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    static const char tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    if (!client_key) client_key = "";
    char comb[160];
    size_t kl = strlen(client_key); if (kl > 100) kl = 100;
    memcpy(comb, client_key, kl);
    memcpy(comb + kl, guid, sizeof(guid));
    uint8_t dig[20];
    cadl_ws_sha1((const uint8_t *)comb, kl + sizeof(guid) - 1, dig);
    size_t o = 0;
    for (size_t i = 0; i < 20; i += 3) {
        uint32_t v = ((uint32_t)dig[i]) << 16;
        if (i + 1 < 20) v |= ((uint32_t)dig[i+1]) << 8;
        if (i + 2 < 20) v |= (uint32_t)dig[i+2];
        g_cadl_ws.accept_buf[o++] = tbl[(v >> 18) & 63u];
        g_cadl_ws.accept_buf[o++] = tbl[(v >> 12) & 63u];
        g_cadl_ws.accept_buf[o++] = (i + 1 < 20) ? tbl[(v >> 6) & 63u] : '=';
        g_cadl_ws.accept_buf[o++] = (i + 2 < 20) ? tbl[v & 63u] : '=';
    }
    g_cadl_ws.accept_buf[o] = '\0';
    return g_cadl_ws.accept_buf;
}

int32_t cadl_ws_encode_frame(int32_t opcode, const char *payload, int32_t masked, uint32_t mask_key) {
    if (!payload) payload = "";
    size_t plen = strlen(payload);
    if (plen > 3900) plen = 3900;
    size_t pos = 0;
    g_cadl_ws.wire[pos++] = (uint8_t)(0x80u | ((uint32_t)opcode & 0x0Fu));
    uint8_t mbit = masked ? 0x80u : 0x00u;
    if (plen <= 125) {
        g_cadl_ws.wire[pos++] = (uint8_t)(mbit | plen);
    } else {
        g_cadl_ws.wire[pos++] = (uint8_t)(mbit | 126u);
        g_cadl_ws.wire[pos++] = (uint8_t)((plen >> 8) & 0xFFu);
        g_cadl_ws.wire[pos++] = (uint8_t)(plen & 0xFFu);
    }
    uint8_t mk[4] = {
        (uint8_t)(mask_key >> 24), (uint8_t)(mask_key >> 16),
        (uint8_t)(mask_key >> 8), (uint8_t)(mask_key)
    };
    if (masked) { memcpy(g_cadl_ws.wire + pos, mk, 4); pos += 4; }
    for (size_t i = 0; i < plen; i++) {
        uint8_t b = (uint8_t)payload[i];
        g_cadl_ws.wire[pos++] = masked ? (uint8_t)(b ^ mk[i & 3]) : b;
    }
    g_cadl_ws.wire_len = (int32_t)pos;
    return g_cadl_ws.wire_len;
}

int32_t cadl_ws_encoded_len(void) { return g_cadl_ws.wire_len; }

int32_t cadl_ws_decode_last_frame(void) {
    if (g_cadl_ws.wire_len < 2) return 0;
    const uint8_t *w = g_cadl_ws.wire;
    g_cadl_ws.dec_opcode = (int32_t)(w[0] & 0x0Fu);
    g_cadl_ws.dec_masked = (w[1] & 0x80u) ? 1 : 0;
    size_t plen = w[1] & 0x7Fu;
    size_t pos = 2;
    if (plen == 126) {
        if (g_cadl_ws.wire_len < 4) return 0;
        plen = ((size_t)w[2] << 8) | (size_t)w[3];
        pos = 4;
    }
    uint8_t mk[4] = {0, 0, 0, 0};
    if (g_cadl_ws.dec_masked) {
        if ((int32_t)(pos + 4) > g_cadl_ws.wire_len) return 0;
        memcpy(mk, w + pos, 4); pos += 4;
    }
    if ((int32_t)(pos + plen) > g_cadl_ws.wire_len) return 0;
    for (size_t i = 0; i < plen; i++) {
        g_cadl_ws.dec_payload[i] = (char)(g_cadl_ws.dec_masked ? (w[pos + i] ^ mk[i & 3]) : w[pos + i]);
    }
    g_cadl_ws.dec_payload[plen] = '\0';
    return 1;
}

int32_t cadl_ws_decoded_opcode(void) { return g_cadl_ws.dec_opcode; }
int32_t cadl_ws_decoded_masked(void) { return g_cadl_ws.dec_masked; }
const char *cadl_ws_decoded_payload(void) { return g_cadl_ws.dec_payload; }

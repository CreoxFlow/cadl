/* cadl-pack C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_PK_MAX_ENTRIES 128
#define CADL_PK_PATH_LEN    96

typedef struct {
    char     vpath[CADL_PK_PATH_LEN];
    uint8_t *data;
    uint32_t size;
    uint32_t crc;
} cadl_pk_entry_t;

static struct {
    int32_t         bcount;
    cadl_pk_entry_t bentries[CADL_PK_MAX_ENTRIES];
    int32_t         mcount;
    cadl_pk_entry_t mentries[CADL_PK_MAX_ENTRIES];
} g_cadl_pk;

static char g_cadl_pk_read_buf[65536];

static uint32_t cadl_pk_fnv1a(const uint8_t *d, size_t n) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n; i++) { h ^= (uint32_t)d[i]; h *= 16777619u; }
    return h;
}

static void cadl_pk_xor_crypt(uint8_t *buf, size_t n, uint32_t key) {
    if (key == 0u) return;
    uint32_t s = key;
    for (size_t i = 0; i < n; i++) {
        s ^= s << 13; s ^= s >> 17; s ^= s << 5;
        buf[i] ^= (uint8_t)(s & 0xFFu);
    }
}

static size_t cadl_pk_rle_enc(const uint8_t *src, size_t len, uint8_t *dst, size_t cap) {
    size_t i = 0, o = 0;
    while (i < len) {
        size_t run = 1;
        while (i + run < len && src[i + run] == src[i] && run < 127) run++;
        if (run >= 3) {
            if (o + 2 > cap) return 0;
            dst[o++] = (uint8_t)(0x80u | run);
            dst[o++] = src[i];
            i += run;
        } else {
            size_t st = i, lit = 0;
            while (i < len && lit < 127) {
                size_t r = 1;
                while (i + r < len && src[i + r] == src[i] && r < 3) r++;
                if (r >= 3 && lit > 0) break;
                i++; lit++;
            }
            if (o + 1 + lit > cap) return 0;
            dst[o++] = (uint8_t)lit;
            memcpy(dst + o, src + st, lit);
            o += lit;
        }
    }
    return o;
}

static size_t cadl_pk_rle_dec(const uint8_t *src, size_t len, uint8_t *dst, size_t cap) {
    size_t i = 0, o = 0;
    while (i < len) {
        uint8_t tag = src[i++];
        if (tag & 0x80u) {
            size_t run = tag & 0x7Fu;
            if (i >= len || o + run > cap) return 0;
            memset(dst + o, src[i++], run);
            o += run;
        } else {
            size_t lit = tag;
            if (i + lit > len || o + lit > cap) return 0;
            memcpy(dst + o, src + i, lit);
            i += lit; o += lit;
        }
    }
    return o;
}

void cadl_pak_build_begin(void) {
    for (int32_t i = 0; i < g_cadl_pk.bcount; i++) { free(g_cadl_pk.bentries[i].data); g_cadl_pk.bentries[i].data = NULL; }
    g_cadl_pk.bcount = 0;
}

static int32_t cadl_pk_add_bytes(const char *vpath, const uint8_t *bytes, uint32_t sz) {
    if (!vpath || g_cadl_pk.bcount >= CADL_PK_MAX_ENTRIES) return 0;
    cadl_pk_entry_t *e = &g_cadl_pk.bentries[g_cadl_pk.bcount++];
    memset(e, 0, sizeof(*e));
    strncpy(e->vpath, vpath, CADL_PK_PATH_LEN - 1);
    e->data = (uint8_t *)malloc(sz > 0 ? sz : 1);
    if (!e->data) { g_cadl_pk.bcount--; return 0; }
    if (sz > 0) memcpy(e->data, bytes, sz);
    e->size = sz;
    e->crc = cadl_pk_fnv1a(e->data, sz);
    return 1;
}

int32_t cadl_pak_build_add_text(const char *vpath, const char *text) {
    if (!text) return 0;
    return cadl_pk_add_bytes(vpath, (const uint8_t *)text, (uint32_t)strlen(text));
}

int32_t cadl_pak_build_add_file(const char *vpath, const char *disk_path) {
    if (!disk_path) return 0;
    FILE *f = fopen(disk_path, "rb");
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz < 0 || sz > 4194304) { fclose(f); return 0; }
    uint8_t *buf = (uint8_t *)malloc(sz > 0 ? (size_t)sz : 1);
    if (!buf) { fclose(f); return 0; }
    if (sz > 0 && fread(buf, 1, (size_t)sz, f) != (size_t)sz) { free(buf); fclose(f); return 0; }
    fclose(f);
    int32_t ok = cadl_pk_add_bytes(vpath, buf, (uint32_t)sz);
    free(buf);
    return ok;
}

int32_t cadl_pak_build_write(const char *pak_path, int32_t compress, uint32_t xor_key) {
    if (!pak_path) return 0;
    FILE *f = fopen(pak_path, "wb");
    if (!f) return 0;
    uint32_t cnt = (uint32_t)g_cadl_pk.bcount;
    fwrite("CPAK", 1, 4, f);
    fwrite(&cnt, 4, 1, f);
    for (int32_t i = 0; i < g_cadl_pk.bcount; i++) {
        cadl_pk_entry_t *e = &g_cadl_pk.bentries[i];
        uint8_t plen = (uint8_t)strlen(e->vpath);
        uint8_t flags = 0;
        uint8_t *payload = (uint8_t *)malloc(e->size * 2 + 64);
        if (!payload) { fclose(f); return 0; }
        uint32_t stored_sz = e->size;
        if (compress && e->size > 0) {
            size_t clen = cadl_pk_rle_enc(e->data, e->size, payload, e->size * 2 + 64);
            if (clen > 0 && clen < e->size) { stored_sz = (uint32_t)clen; flags |= 1u; }
            else memcpy(payload, e->data, e->size);
        } else if (e->size > 0) {
            memcpy(payload, e->data, e->size);
        }
        if (xor_key != 0u) {
            cadl_pk_xor_crypt(payload, stored_sz, xor_key ^ (uint32_t)(i * 2654435761u));
            flags |= 2u;
        }
        fwrite(&plen, 1, 1, f);
        fwrite(&flags, 1, 1, f);
        fwrite(e->vpath, 1, plen, f);
        fwrite(&e->size, 4, 1, f);
        fwrite(&stored_sz, 4, 1, f);
        fwrite(&e->crc, 4, 1, f);
        if (stored_sz > 0) fwrite(payload, 1, stored_sz, f);
        free(payload);
    }
    fclose(f);
    return 1;
}

void cadl_pak_unmount(void) {
    for (int32_t i = 0; i < g_cadl_pk.mcount; i++) { free(g_cadl_pk.mentries[i].data); g_cadl_pk.mentries[i].data = NULL; }
    g_cadl_pk.mcount = 0;
}

int32_t cadl_pak_mount(const char *pak_path, uint32_t xor_key) {
    cadl_pak_unmount();
    if (!pak_path) return 0;
    FILE *f = fopen(pak_path, "rb");
    if (!f) return 0;
    char magic[4];
    uint32_t cnt = 0;
    if (fread(magic, 1, 4, f) != 4 || memcmp(magic, "CPAK", 4) != 0 || fread(&cnt, 4, 1, f) != 1) {
        fclose(f); return 0;
    }
    if (cnt > CADL_PK_MAX_ENTRIES) { fclose(f); return 0; }
    for (uint32_t i = 0; i < cnt; i++) {
        uint8_t plen = 0, flags = 0;
        uint32_t raw_sz = 0, stored_sz = 0, crc = 0;
        if (fread(&plen, 1, 1, f) != 1 || fread(&flags, 1, 1, f) != 1) { fclose(f); cadl_pak_unmount(); return 0; }
        cadl_pk_entry_t *e = &g_cadl_pk.mentries[g_cadl_pk.mcount];
        memset(e, 0, sizeof(*e));
        uint8_t read_pl = plen < CADL_PK_PATH_LEN ? plen : (CADL_PK_PATH_LEN - 1);
        if (fread(e->vpath, 1, read_pl, f) != read_pl) { fclose(f); cadl_pak_unmount(); return 0; }
        if (plen > read_pl) fseek(f, plen - read_pl, SEEK_CUR);
        if (fread(&raw_sz, 4, 1, f) != 1 || fread(&stored_sz, 4, 1, f) != 1 || fread(&crc, 4, 1, f) != 1) {
            fclose(f); cadl_pak_unmount(); return 0;
        }
        uint8_t *sbuf = (uint8_t *)malloc(stored_sz > 0 ? stored_sz : 1);
        if (!sbuf || (stored_sz > 0 && fread(sbuf, 1, stored_sz, f) != stored_sz)) {
            free(sbuf); fclose(f); cadl_pak_unmount(); return 0;
        }
        if (flags & 2u) cadl_pk_xor_crypt(sbuf, stored_sz, xor_key ^ (uint32_t)(i * 2654435761u));
        uint8_t *raw = sbuf;
        if (flags & 1u) {
            raw = (uint8_t *)malloc(raw_sz > 0 ? raw_sz : 1);
            if (!raw || cadl_pk_rle_dec(sbuf, stored_sz, raw, raw_sz) != raw_sz) {
                free(sbuf); free(raw); fclose(f); cadl_pak_unmount(); return 0;
            }
            free(sbuf);
        }
        if (cadl_pk_fnv1a(raw, raw_sz) != crc) {
            free(raw); fclose(f); cadl_pak_unmount(); return 0;
        }
        e->data = raw;
        e->size = raw_sz;
        e->crc = crc;
        g_cadl_pk.mcount++;
    }
    fclose(f);
    return 1;
}

int32_t cadl_pak_entry_count(void) { return g_cadl_pk.mcount; }

static int32_t cadl_pk_find(const char *vpath) {
    if (!vpath) return -1;
    for (int32_t i = 0; i < g_cadl_pk.mcount; i++)
        if (strcmp(g_cadl_pk.mentries[i].vpath, vpath) == 0) return i;
    return -1;
}

int32_t cadl_pak_exists(const char *vpath) { return cadl_pk_find(vpath) >= 0 ? 1 : 0; }
int32_t cadl_pak_entry_size(const char *vpath) {
    int32_t i = cadl_pk_find(vpath);
    return i >= 0 ? (int32_t)g_cadl_pk.mentries[i].size : -1;
}

const char *cadl_pak_read_text(const char *vpath) {
    int32_t i = cadl_pk_find(vpath);
    if (i < 0) return "";
    uint32_t n = g_cadl_pk.mentries[i].size;
    if (n >= sizeof(g_cadl_pk_read_buf)) n = (uint32_t)(sizeof(g_cadl_pk_read_buf) - 1);
    memcpy(g_cadl_pk_read_buf, g_cadl_pk.mentries[i].data, n);
    g_cadl_pk_read_buf[n] = '\0';
    return g_cadl_pk_read_buf;
}

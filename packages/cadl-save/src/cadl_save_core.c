/* cadl-save C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_SV_MAX_ENTRIES 128
#define CADL_SV_KEY_LEN     48
#define CADL_SV_STR_LEN     256

/* Value kinds: 1=INT, 2=FLOAT, 3=BOOL, 4=STR, 5=VEC3 */
typedef struct {
    char    key[CADL_SV_KEY_LEN];
    int32_t kind;
    int32_t iv;
    float   fv;
    float   vx, vy, vz;
    char    sv[CADL_SV_STR_LEN];
} cadl_sv_entry_t;

static struct {
    int32_t version;
    int32_t count;
    int32_t last_bytes;
    cadl_sv_entry_t entries[CADL_SV_MAX_ENTRIES];
} g_cadl_sv;

static char g_cadl_sv_path_ring[8][512];
static int32_t g_cadl_sv_path_idx = 0;

static uint32_t cadl_sv_fnv1a(const uint8_t *data, size_t len) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < len; i++) {
        h ^= (uint32_t)data[i];
        h *= 16777619u;
    }
    return h;
}

static int32_t cadl_sv_find(const char *key) {
    if (!key) return -1;
    for (int32_t i = 0; i < g_cadl_sv.count; i++) {
        if (strcmp(g_cadl_sv.entries[i].key, key) == 0) return i;
    }
    return -1;
}

static int32_t cadl_sv_find_or_add(const char *key) {
    int32_t idx = cadl_sv_find(key);
    if (idx >= 0) return idx;
    if (!key || g_cadl_sv.count >= CADL_SV_MAX_ENTRIES) return -1;
    idx = g_cadl_sv.count++;
    memset(&g_cadl_sv.entries[idx], 0, sizeof(cadl_sv_entry_t));
    strncpy(g_cadl_sv.entries[idx].key, key, CADL_SV_KEY_LEN - 1);
    return idx;
}

void cadl_save_begin(int32_t schema_version) {
    memset(&g_cadl_sv, 0, sizeof(g_cadl_sv));
    g_cadl_sv.version = schema_version > 0 ? schema_version : 1;
}

void cadl_save_set_version(int32_t schema_version) { g_cadl_sv.version = schema_version; }
int32_t cadl_save_version(void) { return g_cadl_sv.version; }
int32_t cadl_save_key_count(void) { return g_cadl_sv.count; }
int32_t cadl_save_has_key(const char *key) { return cadl_sv_find(key) >= 0 ? 1 : 0; }

void cadl_save_set_int(const char *key, int32_t val) {
    int32_t i = cadl_sv_find_or_add(key);
    if (i < 0) return;
    g_cadl_sv.entries[i].kind = 1;
    g_cadl_sv.entries[i].iv = val;
}

void cadl_save_set_float(const char *key, float val) {
    int32_t i = cadl_sv_find_or_add(key);
    if (i < 0) return;
    g_cadl_sv.entries[i].kind = 2;
    g_cadl_sv.entries[i].fv = val;
}

void cadl_save_set_bool(const char *key, int32_t val) {
    int32_t i = cadl_sv_find_or_add(key);
    if (i < 0) return;
    g_cadl_sv.entries[i].kind = 3;
    g_cadl_sv.entries[i].iv = val ? 1 : 0;
}

void cadl_save_set_str(const char *key, const char *val) {
    int32_t i = cadl_sv_find_or_add(key);
    if (i < 0) return;
    g_cadl_sv.entries[i].kind = 4;
    g_cadl_sv.entries[i].sv[0] = '\0';
    if (val) strncpy(g_cadl_sv.entries[i].sv, val, CADL_SV_STR_LEN - 1);
}

void cadl_save_set_vec3(const char *key, float x, float y, float z) {
    int32_t i = cadl_sv_find_or_add(key);
    if (i < 0) return;
    g_cadl_sv.entries[i].kind = 5;
    g_cadl_sv.entries[i].vx = x;
    g_cadl_sv.entries[i].vy = y;
    g_cadl_sv.entries[i].vz = z;
}

int32_t cadl_save_get_int(const char *key, int32_t def_val) {
    int32_t i = cadl_sv_find(key);
    return (i >= 0 && g_cadl_sv.entries[i].kind == 1) ? g_cadl_sv.entries[i].iv : def_val;
}

float cadl_save_get_float(const char *key, float def_val) {
    int32_t i = cadl_sv_find(key);
    if (i < 0) return def_val;
    if (g_cadl_sv.entries[i].kind == 2) return g_cadl_sv.entries[i].fv;
    if (g_cadl_sv.entries[i].kind == 1) return (float)g_cadl_sv.entries[i].iv;
    return def_val;
}

int32_t cadl_save_get_bool(const char *key, int32_t def_val) {
    int32_t i = cadl_sv_find(key);
    return (i >= 0 && g_cadl_sv.entries[i].kind == 3) ? g_cadl_sv.entries[i].iv : def_val;
}

const char *cadl_save_get_str(const char *key, const char *def_val) {
    int32_t i = cadl_sv_find(key);
    return (i >= 0 && g_cadl_sv.entries[i].kind == 4) ? g_cadl_sv.entries[i].sv : (def_val ? def_val : "");
}

float cadl_save_get_vec3_x(const char *key, float def_val) {
    int32_t i = cadl_sv_find(key);
    return (i >= 0 && g_cadl_sv.entries[i].kind == 5) ? g_cadl_sv.entries[i].vx : def_val;
}
float cadl_save_get_vec3_y(const char *key, float def_val) {
    int32_t i = cadl_sv_find(key);
    return (i >= 0 && g_cadl_sv.entries[i].kind == 5) ? g_cadl_sv.entries[i].vy : def_val;
}
float cadl_save_get_vec3_z(const char *key, float def_val) {
    int32_t i = cadl_sv_find(key);
    return (i >= 0 && g_cadl_sv.entries[i].kind == 5) ? g_cadl_sv.entries[i].vz : def_val;
}

int32_t cadl_save_migrate_rename(const char *old_key, const char *new_key) {
    int32_t i = cadl_sv_find(old_key);
    if (i < 0 || !new_key) return 0;
    strncpy(g_cadl_sv.entries[i].key, new_key, CADL_SV_KEY_LEN - 1);
    g_cadl_sv.entries[i].key[CADL_SV_KEY_LEN - 1] = '\0';
    return 1;
}

int32_t cadl_save_migrate_remove(const char *key) {
    int32_t i = cadl_sv_find(key);
    if (i < 0) return 0;
    for (int32_t j = i; j < g_cadl_sv.count - 1; j++) g_cadl_sv.entries[j] = g_cadl_sv.entries[j + 1];
    g_cadl_sv.count--;
    return 1;
}

void cadl_save_migrate_default_int(const char *key, int32_t def_val) {
    if (cadl_sv_find(key) < 0) cadl_save_set_int(key, def_val);
}
void cadl_save_migrate_default_float(const char *key, float def_val) {
    if (cadl_sv_find(key) < 0) cadl_save_set_float(key, def_val);
}
void cadl_save_migrate_default_str(const char *key, const char *def_val) {
    if (cadl_sv_find(key) < 0) cadl_save_set_str(key, def_val);
}

/* JSON Writer / Reader */
int32_t cadl_save_write_json(const char *path) {
    if (!path) return 0;
    FILE *f = fopen(path, "wb");
    if (!f) return 0;
    fprintf(f, "{\n  \"_schema_version\": %d", (int)g_cadl_sv.version);
    for (int32_t i = 0; i < g_cadl_sv.count; i++) {
        cadl_sv_entry_t *e = &g_cadl_sv.entries[i];
        fprintf(f, ",\n  \"%s\": ", e->key);
        if (e->kind == 1) fprintf(f, "%d", (int)e->iv);
        else if (e->kind == 2) fprintf(f, "%.6g", (double)e->fv);
        else if (e->kind == 3) fprintf(f, "%s", e->iv ? "true" : "false");
        else if (e->kind == 4) fprintf(f, "\"%s\"", e->sv);
        else if (e->kind == 5) fprintf(f, "[%.6g, %.6g, %.6g]", (double)e->vx, (double)e->vy, (double)e->vz);
    }
    fprintf(f, "\n}\n");
    long sz = ftell(f);
    fclose(f);
    g_cadl_sv.last_bytes = (int32_t)sz;
    return 1;
}

static const char *cadl_sv_skip_ws(const char *p) {
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    return p;
}

int32_t cadl_save_load_json(const char *path) {
    if (!path) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0 || sz > 1048576) { fclose(f); return 0; }
    char *buf = (char *)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return 0; }
    size_t rd = fread(buf, 1, (size_t)sz, f);
    buf[rd] = '\0';
    fclose(f);

    cadl_save_begin(1);
    const char *p = cadl_sv_skip_ws(buf);
    if (*p != '{') { free(buf); return 0; }
    p++;
    while (*p) {
        p = cadl_sv_skip_ws(p);
        if (*p == '}') break;
        if (*p == ',') { p++; continue; }
        if (*p != '"') break;
        p++;
        char key[CADL_SV_KEY_LEN];
        size_t ki = 0;
        while (*p && *p != '"' && ki + 1 < sizeof(key)) key[ki++] = *p++;
        key[ki] = '\0';
        if (*p == '"') p++;
        p = cadl_sv_skip_ws(p);
        if (*p == ':') p++;
        p = cadl_sv_skip_ws(p);

        if (*p == '"') {
            p++;
            char val[CADL_SV_STR_LEN];
            size_t vi = 0;
            while (*p && *p != '"' && vi + 1 < sizeof(val)) val[vi++] = *p++;
            val[vi] = '\0';
            if (*p == '"') p++;
            cadl_save_set_str(key, val);
        } else if (strncmp(p, "true", 4) == 0) {
            p += 4;
            cadl_save_set_bool(key, 1);
        } else if (strncmp(p, "false", 5) == 0) {
            p += 5;
            cadl_save_set_bool(key, 0);
        } else if (*p == '[') {
            p++;
            float x = (float)strtod(p, (char **)&p);
            p = cadl_sv_skip_ws(p); if (*p == ',') p++;
            float y = (float)strtod(p, (char **)&p);
            p = cadl_sv_skip_ws(p); if (*p == ',') p++;
            float z = (float)strtod(p, (char **)&p);
            while (*p && *p != ']') p++;
            if (*p == ']') p++;
            cadl_save_set_vec3(key, x, y, z);
        } else {
            const char *start = p;
            int is_float = 0;
            while (*p && *p != ',' && *p != '}' && *p != '\n' && *p != '\r' && *p != ' ') {
                if (*p == '.' || *p == 'e' || *p == 'E') is_float = 1;
                p++;
            }
            if (strcmp(key, "_schema_version") == 0) {
                g_cadl_sv.version = atoi(start);
            } else if (is_float) {
                cadl_save_set_float(key, (float)atof(start));
            } else {
                cadl_save_set_int(key, atoi(start));
            }
        }
    }
    free(buf);
    return 1;
}

/* PackBits-style RLE compression for binary payloads */
static size_t cadl_sv_rle_compress(const uint8_t *src, size_t len, uint8_t *dst, size_t cap) {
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
            size_t lit_start = i;
            size_t lit = 0;
            while (i < len && lit < 127) {
                size_t r = 1;
                while (i + r < len && src[i + r] == src[i] && r < 3) r++;
                if (r >= 3 && lit > 0) break;
                i++; lit++;
            }
            if (o + 1 + lit > cap) return 0;
            dst[o++] = (uint8_t)lit;
            memcpy(dst + o, src + lit_start, lit);
            o += lit;
        }
    }
    return o;
}

static size_t cadl_sv_rle_decompress(const uint8_t *src, size_t len, uint8_t *dst, size_t cap) {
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

int32_t cadl_save_write_binary(const char *path, int32_t compress) {
    if (!path) return 0;
    size_t raw_cap = 65536;
    uint8_t *raw = (uint8_t *)malloc(raw_cap);
    if (!raw) return 0;
    size_t pos = 0;
    memcpy(raw + pos, &g_cadl_sv.count, 4); pos += 4;
    for (int32_t i = 0; i < g_cadl_sv.count; i++) {
        cadl_sv_entry_t *e = &g_cadl_sv.entries[i];
        uint8_t klen = (uint8_t)strlen(e->key);
        raw[pos++] = (uint8_t)e->kind;
        raw[pos++] = klen;
        memcpy(raw + pos, e->key, klen); pos += klen;
        if (e->kind == 1 || e->kind == 3) { memcpy(raw + pos, &e->iv, 4); pos += 4; }
        else if (e->kind == 2) { memcpy(raw + pos, &e->fv, 4); pos += 4; }
        else if (e->kind == 4) {
            uint16_t slen = (uint16_t)strlen(e->sv);
            memcpy(raw + pos, &slen, 2); pos += 2;
            memcpy(raw + pos, e->sv, slen); pos += slen;
        } else if (e->kind == 5) {
            memcpy(raw + pos, &e->vx, 4); pos += 4;
            memcpy(raw + pos, &e->vy, 4); pos += 4;
            memcpy(raw + pos, &e->vz, 4); pos += 4;
        }
    }
    uint32_t checksum = cadl_sv_fnv1a(raw, pos);
    uint8_t *payload = raw;
    size_t payload_len = pos;
    uint8_t flags = 0;
    uint8_t *comp = NULL;
    if (compress) {
        comp = (uint8_t *)malloc(pos * 2 + 64);
        if (comp) {
            size_t clen = cadl_sv_rle_compress(raw, pos, comp, pos * 2 + 64);
            if (clen > 0 && clen < pos) {
                payload = comp;
                payload_len = clen;
                flags = 1;
            }
        }
    }

    FILE *f = fopen(path, "wb");
    if (!f) { free(raw); free(comp); return 0; }
    uint8_t hdr[20];
    memcpy(hdr, "CSAV", 4);
    uint32_t ver = (uint32_t)g_cadl_sv.version;
    uint32_t ulen = (uint32_t)pos;
    uint32_t plen = (uint32_t)payload_len;
    hdr[4] = flags; hdr[5] = 0; hdr[6] = 0; hdr[7] = 0;
    memcpy(hdr + 8, &ver, 4);
    memcpy(hdr + 12, &ulen, 4);
    memcpy(hdr + 16, &checksum, 4);
    fwrite(hdr, 1, 20, f);
    fwrite(&plen, 4, 1, f);
    fwrite(payload, 1, payload_len, f);
    fclose(f);
    g_cadl_sv.last_bytes = (int32_t)(24 + payload_len);
    free(raw);
    free(comp);
    return 1;
}

int32_t cadl_save_load_binary(const char *path) {
    if (!path) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    uint8_t hdr[20];
    uint32_t plen = 0;
    if (fread(hdr, 1, 20, f) != 20 || fread(&plen, 4, 1, f) != 1) { fclose(f); return 0; }
    if (memcmp(hdr, "CSAV", 4) != 0) { fclose(f); return 0; }
    uint8_t flags = hdr[4];
    uint32_t ver = 0, ulen = 0, expected_crc = 0;
    memcpy(&ver, hdr + 8, 4);
    memcpy(&ulen, hdr + 12, 4);
    memcpy(&expected_crc, hdr + 16, 4);
    if (ulen == 0 || ulen > 1048576 || plen > 1048576) { fclose(f); return 0; }

    uint8_t *pbuf = (uint8_t *)malloc(plen);
    if (!pbuf || fread(pbuf, 1, plen, f) != plen) { free(pbuf); fclose(f); return 0; }
    fclose(f);

    uint8_t *raw = pbuf;
    if (flags & 1u) {
        raw = (uint8_t *)malloc(ulen);
        if (!raw || cadl_sv_rle_decompress(pbuf, plen, raw, ulen) != ulen) {
            free(pbuf); free(raw); return 0;
        }
        free(pbuf);
    }

    if (cadl_sv_fnv1a(raw, ulen) != expected_crc) { free(raw); return 0; }

    cadl_save_begin((int32_t)ver);
    size_t pos = 0;
    int32_t cnt = 0;
    memcpy(&cnt, raw + pos, 4); pos += 4;
    for (int32_t i = 0; i < cnt && pos < ulen; i++) {
        uint8_t kind = raw[pos++];
        uint8_t klen = raw[pos++];
        char key[CADL_SV_KEY_LEN];
        if (klen >= CADL_SV_KEY_LEN) klen = CADL_SV_KEY_LEN - 1;
        memcpy(key, raw + pos, klen); key[klen] = '\0'; pos += klen;
        if (kind == 1) { int32_t v; memcpy(&v, raw + pos, 4); pos += 4; cadl_save_set_int(key, v); }
        else if (kind == 2) { float v; memcpy(&v, raw + pos, 4); pos += 4; cadl_save_set_float(key, v); }
        else if (kind == 3) { int32_t v; memcpy(&v, raw + pos, 4); pos += 4; cadl_save_set_bool(key, v); }
        else if (kind == 4) {
            uint16_t slen = 0; memcpy(&slen, raw + pos, 2); pos += 2;
            char sv[CADL_SV_STR_LEN];
            uint16_t copy_len = slen < CADL_SV_STR_LEN ? slen : (CADL_SV_STR_LEN - 1);
            memcpy(sv, raw + pos, copy_len); sv[copy_len] = '\0'; pos += slen;
            cadl_save_set_str(key, sv);
        } else if (kind == 5) {
            float x, y, z;
            memcpy(&x, raw + pos, 4); pos += 4;
            memcpy(&y, raw + pos, 4); pos += 4;
            memcpy(&z, raw + pos, 4); pos += 4;
            cadl_save_set_vec3(key, x, y, z);
        }
    }
    free(raw);
    return 1;
}

int32_t cadl_save_last_bytes_written(void) { return g_cadl_sv.last_bytes; }

const char *cadl_save_slot_path(const char *dir, int32_t slot, const char *ext) {
    char *buf = g_cadl_sv_path_ring[g_cadl_sv_path_idx & 7];
    g_cadl_sv_path_idx++;
    snprintf(buf, 512, "%s/slot_%d.%s", dir ? dir : ".", (int)slot, ext ? ext : "csav");
    return buf;
}

int32_t cadl_save_slot_exists(const char *dir, int32_t slot, const char *ext) {
    const char *p = cadl_save_slot_path(dir, slot, ext);
    FILE *f = fopen(p, "rb");
    if (!f) return 0;
    fclose(f);
    return 1;
}

int32_t cadl_save_slot_delete(const char *dir, int32_t slot, const char *ext) {
    const char *p = cadl_save_slot_path(dir, slot, ext);
    return remove(p) == 0 ? 1 : 0;
}

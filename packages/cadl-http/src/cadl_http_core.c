/* cadl-http C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define CADL_HT_MAX_HDRS   32
#define CADL_HT_MAX_PARAMS 16

typedef struct { char k[64]; char v[256]; } cadl_ht_kv_t;

static struct {
    char         method[16];
    char         path[256];
    char         query[256];
    char         body[2048];
    int32_t      hdr_count;
    cadl_ht_kv_t hdrs[CADL_HT_MAX_HDRS];
    int32_t      param_count;
    cadl_ht_kv_t params[CADL_HT_MAX_PARAMS];
} g_cadl_ht;

static char g_cadl_ht_ring[4][4096];
static int32_t g_cadl_ht_ridx = 0;

static char *cadl_ht_buf(void) {
    char *b = g_cadl_ht_ring[g_cadl_ht_ridx & 3];
    g_cadl_ht_ridx++;
    b[0] = '\0';
    return b;
}

static int cadl_ht_ieq(const char *a, const char *b) {
    while (*a && *b) {
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) return 0;
        a++; b++;
    }
    return *a == '\0' && *b == '\0';
}

void cadl_http_reset(void) {
    memset(&g_cadl_ht, 0, sizeof(g_cadl_ht));
}

const char *cadl_http_build_request(const char *method, const char *path, const char *host,
                                    const char *content_type, const char *body) {
    char *out = cadl_ht_buf();
    if (!method) method = "GET";
    if (!path) path = "/";
    if (!host) host = "localhost";
    if (!body) body = "";
    size_t blen = strlen(body);
    if (content_type && content_type[0]) {
        snprintf(out, 4096, "%s %s HTTP/1.1\r\nHost: %s\r\nContent-Type: %s\r\nContent-Length: %u\r\n\r\n%s",
                 method, path, host, content_type, (unsigned)blen, body);
    } else {
        snprintf(out, 4096, "%s %s HTTP/1.1\r\nHost: %s\r\nContent-Length: %u\r\n\r\n%s",
                 method, path, host, (unsigned)blen, body);
    }
    return out;
}

const char *cadl_http_build_response(int32_t status_code, const char *status_text,
                                     const char *content_type, const char *body) {
    char *out = cadl_ht_buf();
    if (!status_text) status_text = "OK";
    if (!content_type) content_type = "text/plain";
    if (!body) body = "";
    snprintf(out, 4096, "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %u\r\nConnection: close\r\n\r\n%s",
             (int)status_code, status_text, content_type, (unsigned)strlen(body), body);
    return out;
}

int32_t cadl_http_parse_request(const char *raw_http) {
    cadl_http_reset();
    if (!raw_http || !raw_http[0]) return 0;
    const char *eol = strstr(raw_http, "\r\n");
    if (!eol) return 0;
    char req_line[512];
    size_t rl = (size_t)(eol - raw_http);
    if (rl >= sizeof(req_line)) rl = sizeof(req_line) - 1;
    memcpy(req_line, raw_http, rl); req_line[rl] = '\0';

    char full_path[384];
    if (sscanf(req_line, "%15s %383s", g_cadl_ht.method, full_path) != 2) return 0;
    char *q = strchr(full_path, '?');
    if (q) {
        *q = '\0';
        strncpy(g_cadl_ht.query, q + 1, sizeof(g_cadl_ht.query) - 1);
    }
    strncpy(g_cadl_ht.path, full_path, sizeof(g_cadl_ht.path) - 1);

    const char *p = eol + 2;
    while (*p) {
        if (p[0] == '\r' && p[1] == '\n') { p += 2; break; }
        const char *neol = strstr(p, "\r\n");
        if (!neol) break;
        const char *col = strchr(p, ':');
        if (col && col < neol && g_cadl_ht.hdr_count < CADL_HT_MAX_HDRS) {
            cadl_ht_kv_t *kv = &g_cadl_ht.hdrs[g_cadl_ht.hdr_count++];
            size_t kl = (size_t)(col - p); if (kl > 63) kl = 63;
            memcpy(kv->k, p, kl); kv->k[kl] = '\0';
            const char *vs = col + 1;
            while (vs < neol && (*vs == ' ' || *vs == '\t')) vs++;
            size_t vl = (size_t)(neol - vs); if (vl > 255) vl = 255;
            memcpy(kv->v, vs, vl); kv->v[vl] = '\0';
        }
        p = neol + 2;
    }
    strncpy(g_cadl_ht.body, p, sizeof(g_cadl_ht.body) - 1);
    return 1;
}

const char *cadl_http_req_method(void) { return g_cadl_ht.method; }
const char *cadl_http_req_path(void) { return g_cadl_ht.path; }
const char *cadl_http_req_body(void) { return g_cadl_ht.body; }

const char *cadl_http_req_header(const char *name) {
    if (!name) return "";
    for (int32_t i = 0; i < g_cadl_ht.hdr_count; i++)
        if (cadl_ht_ieq(g_cadl_ht.hdrs[i].k, name)) return g_cadl_ht.hdrs[i].v;
    return "";
}

const char *cadl_http_req_query(const char *key) {
    if (!key || !g_cadl_ht.query[0]) return "";
    size_t klen = strlen(key);
    const char *p = g_cadl_ht.query;
    while (*p) {
        const char *amp = strchr(p, '&');
        size_t seg_len = amp ? (size_t)(amp - p) : strlen(p);
        if (seg_len > klen && strncmp(p, key, klen) == 0 && p[klen] == '=') {
            char *out = cadl_ht_buf();
            size_t vlen = seg_len - klen - 1;
            if (vlen > 255) vlen = 255;
            memcpy(out, p + klen + 1, vlen);
            out[vlen] = '\0';
            return out;
        }
        if (!amp) break;
        p = amp + 1;
    }
    return "";
}

int32_t cadl_http_route_match(const char *pattern, const char *path) {
    g_cadl_ht.param_count = 0;
    if (!pattern || !path) return 0;
    const char *pp = pattern, *sp = path;
    while (*pp && *sp) {
        if (*pp == '/') {
            if (*sp != '/') return 0;
            pp++; sp++;
            continue;
        }
        const char *p_end = strchr(pp, '/');
        const char *s_end = strchr(sp, '/');
        size_t pl = p_end ? (size_t)(p_end - pp) : strlen(pp);
        size_t sl = s_end ? (size_t)(s_end - sp) : strlen(sp);
        if (*pp == ':') {
            if (sl == 0) return 0;
            if (g_cadl_ht.param_count < CADL_HT_MAX_PARAMS) {
                cadl_ht_kv_t *kv = &g_cadl_ht.params[g_cadl_ht.param_count++];
                size_t kl = pl - 1; if (kl > 63) kl = 63;
                memcpy(kv->k, pp + 1, kl); kv->k[kl] = '\0';
                size_t vl = sl; if (vl > 255) vl = 255;
                memcpy(kv->v, sp, vl); kv->v[vl] = '\0';
            }
        } else {
            if (pl != sl || strncmp(pp, sp, pl) != 0) return 0;
        }
        pp += pl; sp += sl;
    }
    return (*pp == '\0' && *sp == '\0') ? 1 : 0;
}

const char *cadl_http_route_param(const char *name) {
    if (!name) return "";
    for (int32_t i = 0; i < g_cadl_ht.param_count; i++)
        if (strcmp(g_cadl_ht.params[i].k, name) == 0) return g_cadl_ht.params[i].v;
    return "";
}

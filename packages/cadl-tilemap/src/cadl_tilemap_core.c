/* cadl-tilemap C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_TM_MAX_MAPS      8
#define CADL_TM_MAX_TILES     16384
#define CADL_TM_MAX_COLLIDERS 1024
#define CADL_TM_MAX_SPAWNS    256

typedef struct { float x, y, w, h; } cadl_tm_rect_t;
typedef struct { char name[48]; float x, y; } cadl_tm_spawn_t;

typedef struct {
    int32_t active;
    int32_t width, height, tile_size;
    int32_t tiles[CADL_TM_MAX_TILES];
    int32_t collider_count;
    cadl_tm_rect_t colliders[CADL_TM_MAX_COLLIDERS];
    int32_t spawn_count;
    cadl_tm_spawn_t spawns[CADL_TM_MAX_SPAWNS];
} cadl_tm_map_t;

static cadl_tm_map_t g_cadl_tm[CADL_TM_MAX_MAPS];

void cadl_tm_reset(void) {
    memset(g_cadl_tm, 0, sizeof(g_cadl_tm));
}

static char *cadl_tm_read_file(const char *path) {
    if (!path) return NULL;
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0 || sz > 4194304) { fclose(f); return NULL; }
    char *buf = (char *)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return NULL; }
    size_t rd = fread(buf, 1, (size_t)sz, f);
    buf[rd] = '\0';
    fclose(f);
    return buf;
}

static int32_t cadl_tm_find_int(const char *src, const char *key, int32_t def_v) {
    const char *p = strstr(src, key);
    if (!p) return def_v;
    p = strchr(p + strlen(key), ':');
    if (!p) return def_v;
    return atoi(p + 1);
}

static void cadl_tm_build_colliders(cadl_tm_map_t *m) {
    m->collider_count = 0;
    int32_t w = m->width, h = m->height;
    if (w <= 0 || h <= 0 || w * h > CADL_TM_MAX_TILES) return;
    uint8_t visited[CADL_TM_MAX_TILES];
    memset(visited, 0, (size_t)(w * h));
    float ts = (float)(m->tile_size > 0 ? m->tile_size : 16);

    /* Greedy 2D rectangle merging for minimal physics bodies */
    for (int32_t y = 0; y < h; y++) {
        for (int32_t x = 0; x < w; x++) {
            int32_t idx = y * w + x;
            if (visited[idx] || m->tiles[idx] == 0) continue;
            int32_t rw = 1;
            while (x + rw < w && !visited[y * w + (x + rw)] && m->tiles[y * w + (x + rw)] != 0) rw++;
            int32_t rh = 1;
            int32_t can_grow = 1;
            while (y + rh < h && can_grow) {
                for (int32_t dx = 0; dx < rw; dx++) {
                    int32_t ni = (y + rh) * w + (x + dx);
                    if (visited[ni] || m->tiles[ni] == 0) { can_grow = 0; break; }
                }
                if (can_grow) rh++;
            }
            for (int32_t dy = 0; dy < rh; dy++)
                for (int32_t dx = 0; dx < rw; dx++)
                    visited[(y + dy) * w + (x + dx)] = 1;
            if (m->collider_count < CADL_TM_MAX_COLLIDERS) {
                cadl_tm_rect_t *r = &m->colliders[m->collider_count++];
                r->x = (float)x * ts;
                r->y = (float)y * ts;
                r->w = (float)rw * ts;
                r->h = (float)rh * ts;
            }
        }
    }
}

static int32_t cadl_tm_alloc_map(void) {
    for (int32_t i = 0; i < CADL_TM_MAX_MAPS; i++) {
        if (!g_cadl_tm[i].active) {
            memset(&g_cadl_tm[i], 0, sizeof(cadl_tm_map_t));
            g_cadl_tm[i].active = 1;
            return i;
        }
    }
    return -1;
}

static void cadl_tm_parse_int_array(const char *p, int32_t *out, int32_t max_n) {
    const char *b = strchr(p, '[');
    if (!b) return;
    b++;
    int32_t idx = 0;
    while (*b && *b != ']' && idx < max_n) {
        while (*b == ' ' || *b == '\t' || *b == '\r' || *b == '\n' || *b == ',') b++;
        if (*b == ']' || *b == '\0') break;
        char *endp = NULL;
        long v = strtol(b, &endp, 10);
        if (endp == b) break;
        out[idx++] = (int32_t)v;
        b = endp;
    }
}

int32_t cadl_tm_load_tiled_json(const char *path) {
    char *buf = cadl_tm_read_file(path);
    if (!buf) return -1;
    int32_t id = cadl_tm_alloc_map();
    if (id < 0) { free(buf); return -1; }
    cadl_tm_map_t *m = &g_cadl_tm[id];
    m->width = cadl_tm_find_int(buf, "\"width\"", 0);
    m->height = cadl_tm_find_int(buf, "\"height\"", 0);
    m->tile_size = cadl_tm_find_int(buf, "\"tilewidth\"", 16);

    const char *data_p = strstr(buf, "\"data\"");
    if (data_p && m->width > 0 && m->height > 0) {
        int32_t total = m->width * m->height;
        if (total > CADL_TM_MAX_TILES) total = CADL_TM_MAX_TILES;
        cadl_tm_parse_int_array(data_p, m->tiles, total);
    }

    /* Parse Tiled objectgroup spawns ("objects": [ { "name": "...", "x": ..., "y": ... } ]) */
    const char *objs = strstr(buf, "\"objects\"");
    if (objs) {
        const char *p = objs;
        while ((p = strstr(p, "\"name\"")) != NULL && m->spawn_count < CADL_TM_MAX_SPAWNS) {
            const char *q1 = strchr(p + 6, '"');
            if (!q1) break;
            q1++;
            const char *q2 = strchr(q1, '"');
            if (!q2) break;
            const char *px = strstr(q2, "\"x\"");
            const char *py = strstr(q2, "\"y\"");
            if (px && py && (px - q2) < 160 && (py - q2) < 200) {
                cadl_tm_spawn_t *s = &m->spawns[m->spawn_count++];
                size_t nl = (size_t)(q2 - q1);
                if (nl > 47) nl = 47;
                memcpy(s->name, q1, nl);
                s->name[nl] = '\0';
                const char *cx = strchr(px, ':');
                const char *cy = strchr(py, ':');
                s->x = cx ? (float)atof(cx + 1) : 0.0f;
                s->y = cy ? (float)atof(cy + 1) : 0.0f;
            }
            p = q2 + 1;
        }
    }

    cadl_tm_build_colliders(m);
    free(buf);
    return id;
}

int32_t cadl_tm_load_ldtk_json(const char *path) {
    char *buf = cadl_tm_read_file(path);
    if (!buf) return -1;
    int32_t id = cadl_tm_alloc_map();
    if (id < 0) { free(buf); return -1; }
    cadl_tm_map_t *m = &g_cadl_tm[id];
    m->width = cadl_tm_find_int(buf, "\"__cWid\"", 0);
    m->height = cadl_tm_find_int(buf, "\"__cHei\"", 0);
    m->tile_size = cadl_tm_find_int(buf, "\"__gridSize\"", 16);

    const char *ig = strstr(buf, "\"intGridCsv\"");
    if (ig && m->width > 0 && m->height > 0) {
        int32_t total = m->width * m->height;
        if (total > CADL_TM_MAX_TILES) total = CADL_TM_MAX_TILES;
        cadl_tm_parse_int_array(ig, m->tiles, total);
    }

    /* Parse LDtk entityInstances ("__identifier": "...", "px": [x, y]) */
    const char *ents = strstr(buf, "\"entityInstances\"");
    if (ents) {
        const char *p = ents;
        while ((p = strstr(p, "\"__identifier\"")) != NULL && m->spawn_count < CADL_TM_MAX_SPAWNS) {
            const char *q1 = strchr(p + 14, '"');
            if (!q1) break;
            q1++;
            const char *q2 = strchr(q1, '"');
            if (!q2) break;
            const char *ppx = strstr(q2, "\"px\"");
            if (ppx && (ppx - q2) < 200) {
                const char *lb = strchr(ppx, '[');
                if (lb) {
                    int32_t xy[2] = {0, 0};
                    cadl_tm_parse_int_array(lb, xy, 2);
                    cadl_tm_spawn_t *s = &m->spawns[m->spawn_count++];
                    size_t nl = (size_t)(q2 - q1);
                    if (nl > 47) nl = 47;
                    memcpy(s->name, q1, nl);
                    s->name[nl] = '\0';
                    s->x = (float)xy[0];
                    s->y = (float)xy[1];
                }
            }
            p = q2 + 1;
        }
    }

    cadl_tm_build_colliders(m);
    free(buf);
    return id;
}

int32_t cadl_tm_width(int32_t map) { return (map >= 0 && map < CADL_TM_MAX_MAPS) ? g_cadl_tm[map].width : 0; }
int32_t cadl_tm_height(int32_t map) { return (map >= 0 && map < CADL_TM_MAX_MAPS) ? g_cadl_tm[map].height : 0; }
int32_t cadl_tm_tile_size(int32_t map) { return (map >= 0 && map < CADL_TM_MAX_MAPS) ? g_cadl_tm[map].tile_size : 0; }

int32_t cadl_tm_tile_at(int32_t map, int32_t tx, int32_t ty) {
    if (map < 0 || map >= CADL_TM_MAX_MAPS || !g_cadl_tm[map].active) return 0;
    cadl_tm_map_t *m = &g_cadl_tm[map];
    if (tx < 0 || ty < 0 || tx >= m->width || ty >= m->height) return 0;
    return m->tiles[ty * m->width + tx];
}

int32_t cadl_tm_is_solid_world(int32_t map, float wx, float wy) {
    if (map < 0 || map >= CADL_TM_MAX_MAPS || !g_cadl_tm[map].active) return 0;
    cadl_tm_map_t *m = &g_cadl_tm[map];
    if (m->tile_size <= 0 || wx < 0.0f || wy < 0.0f) return 0;
    return cadl_tm_tile_at(map, (int32_t)(wx / (float)m->tile_size), (int32_t)(wy / (float)m->tile_size)) != 0 ? 1 : 0;
}

int32_t cadl_tm_collider_count(int32_t map) { return (map >= 0 && map < CADL_TM_MAX_MAPS) ? g_cadl_tm[map].collider_count : 0; }
float cadl_tm_collider_x(int32_t map, int32_t i) { return (map >= 0 && map < CADL_TM_MAX_MAPS && i >= 0 && i < g_cadl_tm[map].collider_count) ? g_cadl_tm[map].colliders[i].x : 0.0f; }
float cadl_tm_collider_y(int32_t map, int32_t i) { return (map >= 0 && map < CADL_TM_MAX_MAPS && i >= 0 && i < g_cadl_tm[map].collider_count) ? g_cadl_tm[map].colliders[i].y : 0.0f; }
float cadl_tm_collider_w(int32_t map, int32_t i) { return (map >= 0 && map < CADL_TM_MAX_MAPS && i >= 0 && i < g_cadl_tm[map].collider_count) ? g_cadl_tm[map].colliders[i].w : 0.0f; }
float cadl_tm_collider_h(int32_t map, int32_t i) { return (map >= 0 && map < CADL_TM_MAX_MAPS && i >= 0 && i < g_cadl_tm[map].collider_count) ? g_cadl_tm[map].colliders[i].h : 0.0f; }

int32_t cadl_tm_spawn_count(int32_t map) { return (map >= 0 && map < CADL_TM_MAX_MAPS) ? g_cadl_tm[map].spawn_count : 0; }
const char *cadl_tm_spawn_name(int32_t map, int32_t i) { return (map >= 0 && map < CADL_TM_MAX_MAPS && i >= 0 && i < g_cadl_tm[map].spawn_count) ? g_cadl_tm[map].spawns[i].name : ""; }
float cadl_tm_spawn_x(int32_t map, int32_t i) { return (map >= 0 && map < CADL_TM_MAX_MAPS && i >= 0 && i < g_cadl_tm[map].spawn_count) ? g_cadl_tm[map].spawns[i].x : 0.0f; }
float cadl_tm_spawn_y(int32_t map, int32_t i) { return (map >= 0 && map < CADL_TM_MAX_MAPS && i >= 0 && i < g_cadl_tm[map].spawn_count) ? g_cadl_tm[map].spawns[i].y : 0.0f; }

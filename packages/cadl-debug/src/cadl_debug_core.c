/* cadl-debug C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_DB_MAX_GIZMOS 2048
#define CADL_DB_MAX_VARS   64
#define CADL_DB_HIST_LEN   120
#define CADL_DB_MAX_LOGS   64

typedef struct {
    int32_t  kind; /* 1=LINE, 2=BOX, 3=SPHERE, 4=RAY */
    float    a[3], b[3];
    uint32_t rgba;
} cadl_db_gizmo_t;

typedef struct {
    char  name[48];
    float val, min_v, max_v;
} cadl_db_var_t;

static struct {
    int32_t         visible;
    int32_t         gizmo_count;
    cadl_db_gizmo_t gizmos[CADL_DB_MAX_GIZMOS];
    int32_t         var_count;
    cadl_db_var_t   vars[CADL_DB_MAX_VARS];
    float           frame_hist[CADL_DB_HIST_LEN];
    int32_t         hist_count;
    int32_t         hist_head;
    int32_t         log_count;
    char            logs[CADL_DB_MAX_LOGS][160];
} g_cadl_db;

void cadl_dbg_reset(void) {
    memset(&g_cadl_db, 0, sizeof(g_cadl_db));
}

void cadl_dbg_set_visible(int32_t visible) { g_cadl_db.visible = visible ? 1 : 0; }
void cadl_dbg_toggle_visible(void) { g_cadl_db.visible = g_cadl_db.visible ? 0 : 1; }
int32_t cadl_dbg_visible(void) { return g_cadl_db.visible; }

void cadl_dbg_begin_frame(float frame_ms) {
    g_cadl_db.gizmo_count = 0;
    if (frame_ms > 0.0f) {
        g_cadl_db.frame_hist[g_cadl_db.hist_head] = frame_ms;
        g_cadl_db.hist_head = (g_cadl_db.hist_head + 1) % CADL_DB_HIST_LEN;
        if (g_cadl_db.hist_count < CADL_DB_HIST_LEN) g_cadl_db.hist_count++;
    }
}

static void cadl_db_push_gizmo(int32_t kind, float ax, float ay, float az, float bx, float by, float bz, uint32_t rgba) {
    if (!g_cadl_db.visible || g_cadl_db.gizmo_count >= CADL_DB_MAX_GIZMOS) return;
    cadl_db_gizmo_t *g = &g_cadl_db.gizmos[g_cadl_db.gizmo_count++];
    g->kind = kind;
    g->a[0] = ax; g->a[1] = ay; g->a[2] = az;
    g->b[0] = bx; g->b[1] = by; g->b[2] = bz;
    g->rgba = rgba;
}

void cadl_dbg_draw_line(float ax, float ay, float az, float bx, float by, float bz, uint32_t rgba) {
    cadl_db_push_gizmo(1, ax, ay, az, bx, by, bz, rgba);
}
void cadl_dbg_draw_box(float cx, float cy, float cz, float hx, float hy, float hz, uint32_t rgba) {
    cadl_db_push_gizmo(2, cx, cy, cz, hx, hy, hz, rgba);
}
void cadl_dbg_draw_sphere(float cx, float cy, float cz, float radius, uint32_t rgba) {
    cadl_db_push_gizmo(3, cx, cy, cz, radius, 0.0f, 0.0f, rgba);
}
void cadl_dbg_draw_ray(float ox, float oy, float oz, float dx, float dy, float dz, float len, uint32_t rgba) {
    cadl_db_push_gizmo(4, ox, oy, oz, ox + dx * len, oy + dy * len, oz + dz * len, rgba);
}

int32_t cadl_dbg_gizmo_count(void) { return g_cadl_db.gizmo_count; }
int32_t cadl_dbg_gizmo_kind(int32_t idx) {
    return (idx >= 0 && idx < g_cadl_db.gizmo_count) ? g_cadl_db.gizmos[idx].kind : 0;
}

static int32_t cadl_db_find_var(const char *name) {
    if (!name) return -1;
    for (int32_t i = 0; i < g_cadl_db.var_count; i++) {
        if (strcmp(g_cadl_db.vars[i].name, name) == 0) return i;
    }
    return -1;
}

float cadl_dbg_slider(const char *name, float default_val, float min_v, float max_v) {
    int32_t idx = cadl_db_find_var(name);
    if (idx < 0) {
        if (!name || g_cadl_db.var_count >= CADL_DB_MAX_VARS) return default_val;
        idx = g_cadl_db.var_count++;
        strncpy(g_cadl_db.vars[idx].name, name, 47);
        g_cadl_db.vars[idx].name[47] = '\0';
        g_cadl_db.vars[idx].val = default_val;
        g_cadl_db.vars[idx].min_v = min_v;
        g_cadl_db.vars[idx].max_v = max_v;
    }
    float v = g_cadl_db.vars[idx].val;
    if (v < min_v) v = min_v;
    if (v > max_v) v = max_v;
    g_cadl_db.vars[idx].val = v;
    return v;
}

void cadl_dbg_set_var(const char *name, float val) {
    int32_t idx = cadl_db_find_var(name);
    if (idx < 0) {
        if (!name || g_cadl_db.var_count >= CADL_DB_MAX_VARS) return;
        idx = g_cadl_db.var_count++;
        strncpy(g_cadl_db.vars[idx].name, name, 47);
        g_cadl_db.vars[idx].name[47] = '\0';
        g_cadl_db.vars[idx].min_v = -1e9f;
        g_cadl_db.vars[idx].max_v = 1e9f;
    }
    if (val < g_cadl_db.vars[idx].min_v) val = g_cadl_db.vars[idx].min_v;
    if (val > g_cadl_db.vars[idx].max_v) val = g_cadl_db.vars[idx].max_v;
    g_cadl_db.vars[idx].val = val;
}

float cadl_dbg_get_var(const char *name, float default_val) {
    int32_t idx = cadl_db_find_var(name);
    return idx >= 0 ? g_cadl_db.vars[idx].val : default_val;
}

int32_t cadl_dbg_var_count(void) { return g_cadl_db.var_count; }

float cadl_dbg_avg_ms(void) {
    if (g_cadl_db.hist_count <= 0) return 0.0f;
    float s = 0.0f;
    for (int32_t i = 0; i < g_cadl_db.hist_count; i++) s += g_cadl_db.frame_hist[i];
    return s / (float)g_cadl_db.hist_count;
}

float cadl_dbg_p99_ms(void) {
    if (g_cadl_db.hist_count <= 0) return 0.0f;
    float tmp[CADL_DB_HIST_LEN];
    int32_t n = g_cadl_db.hist_count;
    for (int32_t i = 0; i < n; i++) tmp[i] = g_cadl_db.frame_hist[i];
    /* Insertion sort on <=120 floats */
    for (int32_t i = 1; i < n; i++) {
        float key = tmp[i];
        int32_t j = i - 1;
        while (j >= 0 && tmp[j] > key) { tmp[j + 1] = tmp[j]; j--; }
        tmp[j + 1] = key;
    }
    int32_t idx = (n * 99 + 99) / 100 - 1; if (idx < 0) idx = 0; if (idx >= n) idx = n - 1;
    return tmp[idx];
}

float cadl_dbg_fps(void) {
    float avg = cadl_dbg_avg_ms();
    return avg > 1e-4f ? (1000.0f / avg) : 0.0f;
}

void cadl_dbg_console_log(const char *msg) {
    if (!msg) return;
    if (g_cadl_db.log_count >= CADL_DB_MAX_LOGS) {
        for (int32_t i = 0; i < CADL_DB_MAX_LOGS - 1; i++)
            memcpy(g_cadl_db.logs[i], g_cadl_db.logs[i + 1], 160);
        g_cadl_db.log_count = CADL_DB_MAX_LOGS - 1;
    }
    strncpy(g_cadl_db.logs[g_cadl_db.log_count], msg, 159);
    g_cadl_db.logs[g_cadl_db.log_count][159] = '\0';
    g_cadl_db.log_count++;
}

int32_t cadl_dbg_console_exec(const char *cmd_line) {
    if (!cmd_line) return 0;
    if (strcmp(cmd_line, "clear") == 0) {
        g_cadl_db.log_count = 0;
        return 1;
    }
    if (strcmp(cmd_line, "toggle") == 0) {
        cadl_dbg_toggle_visible();
        cadl_dbg_console_log(g_cadl_db.visible ? "overlay=ON" : "overlay=OFF");
        return 1;
    }
    if (strncmp(cmd_line, "set ", 4) == 0) {
        char vname[48];
        float vval = 0.0f;
        if (sscanf(cmd_line + 4, "%47s %f", vname, &vval) == 2) {
            cadl_dbg_set_var(vname, vval);
            char out[128];
            snprintf(out, sizeof(out), "set %s = %.3f", vname, (double)cadl_dbg_get_var(vname, vval));
            cadl_dbg_console_log(out);
            return 1;
        }
    }
    if (strncmp(cmd_line, "get ", 4) == 0) {
        char vname[48];
        if (sscanf(cmd_line + 4, "%47s", vname) == 1) {
            char out[128];
            snprintf(out, sizeof(out), "%s = %.3f", vname, (double)cadl_dbg_get_var(vname, 0.0f));
            cadl_dbg_console_log(out);
            return 1;
        }
    }
    cadl_dbg_console_log("unknown command");
    return 0;
}

int32_t cadl_dbg_console_log_count(void) { return g_cadl_db.log_count; }
const char *cadl_dbg_console_last_log(void) {
    return g_cadl_db.log_count > 0 ? g_cadl_db.logs[g_cadl_db.log_count - 1] : "";
}

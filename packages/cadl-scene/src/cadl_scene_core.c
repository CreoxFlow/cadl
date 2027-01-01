/* cadl-scene C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_SC_MAX_SCENES 32
#define CADL_SC_MAX_STACK  16

static struct {
    char    names[CADL_SC_MAX_SCENES][48];
    int32_t scene_count;
    int32_t stack[CADL_SC_MAX_STACK];
    int32_t depth;
    int32_t entered_flag;
    int32_t exited_flag;

    /* Fade transition state: 0=NONE, 1=FADE_OUT, 2=FADE_IN */
    int32_t trans_phase;
    int32_t trans_target;
    float   trans_half_dur;
    float   trans_timer;
    float   fade_alpha;

    /* Fixed-timestep accumulator */
    float   accumulator;
    float   interp_alpha;
    int32_t tick_count;

} g_cadl_sc;

static char g_cadl_sc_export_buf[512];

void cadl_scene_reset(void) {
    memset(&g_cadl_sc, 0, sizeof(g_cadl_sc));
}

int32_t cadl_scene_register(const char *name) {
    if (!name) return -1;
    for (int32_t i = 0; i < g_cadl_sc.scene_count; i++) {
        if (strcmp(g_cadl_sc.names[i], name) == 0) return i;
    }
    if (g_cadl_sc.scene_count >= CADL_SC_MAX_SCENES) return -1;
    int32_t idx = g_cadl_sc.scene_count++;
    strncpy(g_cadl_sc.names[idx], name, 47);
    g_cadl_sc.names[idx][47] = '\0';
    return idx;
}

int32_t cadl_scene_find(const char *name) {
    if (!name) return -1;
    for (int32_t i = 0; i < g_cadl_sc.scene_count; i++) {
        if (strcmp(g_cadl_sc.names[i], name) == 0) return i;
    }
    return -1;
}

const char *cadl_scene_name(int32_t id) {
    if (id < 0 || id >= g_cadl_sc.scene_count) return "";
    return g_cadl_sc.names[id];
}

int32_t cadl_scene_push(int32_t id) {
    if (id < 0 || id >= g_cadl_sc.scene_count || g_cadl_sc.depth >= CADL_SC_MAX_STACK) return 0;
    g_cadl_sc.stack[g_cadl_sc.depth++] = id;
    g_cadl_sc.entered_flag = 1;
    return 1;
}

int32_t cadl_scene_pop(void) {
    if (g_cadl_sc.depth <= 0) return -1;
    int32_t popped = g_cadl_sc.stack[--g_cadl_sc.depth];
    g_cadl_sc.exited_flag = 1;
    return popped;
}

int32_t cadl_scene_replace(int32_t id) {
    if (id < 0 || id >= g_cadl_sc.scene_count) return 0;
    if (g_cadl_sc.depth == 0) return cadl_scene_push(id);
    g_cadl_sc.stack[g_cadl_sc.depth - 1] = id;
    g_cadl_sc.exited_flag = 1;
    g_cadl_sc.entered_flag = 1;
    return 1;
}

int32_t cadl_scene_current(void) {
    if (g_cadl_sc.depth <= 0) return -1;
    return g_cadl_sc.stack[g_cadl_sc.depth - 1];
}

int32_t cadl_scene_depth(void) { return g_cadl_sc.depth; }

int32_t cadl_scene_at(int32_t stack_idx) {
    if (stack_idx < 0 || stack_idx >= g_cadl_sc.depth) return -1;
    return g_cadl_sc.stack[stack_idx];
}

int32_t cadl_scene_just_entered(void) { return g_cadl_sc.entered_flag; }
int32_t cadl_scene_just_exited(void) { return g_cadl_sc.exited_flag; }

int32_t cadl_scene_is_paused_underneath(int32_t id) {
    if (g_cadl_sc.depth <= 1) return 0;
    for (int32_t i = 0; i < g_cadl_sc.depth - 1; i++) {
        if (g_cadl_sc.stack[i] == id) return 1;
    }
    return 0;
}

void cadl_scene_transition_to(int32_t target_id, float duration_sec) {
    if (target_id < 0 || target_id >= g_cadl_sc.scene_count) return;
    if (duration_sec <= 0.001f) {
        cadl_scene_replace(target_id);
        g_cadl_sc.trans_phase = 0;
        g_cadl_sc.fade_alpha = 0.0f;
        return;
    }
    g_cadl_sc.trans_target = target_id;
    g_cadl_sc.trans_half_dur = duration_sec * 0.5f;
    g_cadl_sc.trans_timer = 0.0f;
    g_cadl_sc.trans_phase = 1; /* FADE_OUT */
}

void cadl_scene_update(float frame_dt) {
    if (frame_dt < 0.0f) frame_dt = 0.0f;
    g_cadl_sc.entered_flag = 0;
    g_cadl_sc.exited_flag = 0;

    if (g_cadl_sc.trans_phase == 1) {
        g_cadl_sc.trans_timer += frame_dt;
        float t = g_cadl_sc.trans_timer / g_cadl_sc.trans_half_dur;
        if (t >= 1.0f) {
            g_cadl_sc.fade_alpha = 1.0f;
            cadl_scene_replace(g_cadl_sc.trans_target);
            g_cadl_sc.trans_phase = 2; /* FADE_IN */
            g_cadl_sc.trans_timer = 0.0f;
        } else {
            g_cadl_sc.fade_alpha = t;
        }
    } else if (g_cadl_sc.trans_phase == 2) {
        g_cadl_sc.trans_timer += frame_dt;
        float t = g_cadl_sc.trans_timer / g_cadl_sc.trans_half_dur;
        if (t >= 1.0f) {
            g_cadl_sc.fade_alpha = 0.0f;
            g_cadl_sc.trans_phase = 0;
        } else {
            g_cadl_sc.fade_alpha = 1.0f - t;
        }
    }
}

float cadl_scene_fade_alpha(void) { return g_cadl_sc.fade_alpha; }
int32_t cadl_scene_is_transitioning(void) { return g_cadl_sc.trans_phase != 0 ? 1 : 0; }

int32_t cadl_scene_step_begin(float frame_dt, float fixed_dt, int32_t max_steps) {
    if (fixed_dt <= 1e-6f) return 0;
    if (frame_dt < 0.0f) frame_dt = 0.0f;
    if (frame_dt > 0.25f) frame_dt = 0.25f; /* prevent spiral of death */
    if (max_steps < 1) max_steps = 1;
    g_cadl_sc.accumulator += frame_dt;
    int32_t steps = 0;
    while (g_cadl_sc.accumulator >= fixed_dt && steps < max_steps) {
        g_cadl_sc.accumulator -= fixed_dt;
        g_cadl_sc.tick_count++;
        steps++;
    }
    g_cadl_sc.interp_alpha = g_cadl_sc.accumulator / fixed_dt;
    if (g_cadl_sc.interp_alpha > 1.0f) g_cadl_sc.interp_alpha = 1.0f;
    return steps;
}

float cadl_scene_interp_alpha(void) { return g_cadl_sc.interp_alpha; }
int32_t cadl_scene_tick_count(void) { return g_cadl_sc.tick_count; }

const char *cadl_scene_export_state(void) {
    int pos = snprintf(g_cadl_sc_export_buf, sizeof(g_cadl_sc_export_buf),
                       "CSC1|%d|%d|", (int)g_cadl_sc.tick_count, (int)g_cadl_sc.depth);
    for (int32_t i = 0; i < g_cadl_sc.depth && pos < 480; i++) {
        pos += snprintf(g_cadl_sc_export_buf + pos, sizeof(g_cadl_sc_export_buf) - (size_t)pos,
                        "%s%s", i > 0 ? "," : "", cadl_scene_name(g_cadl_sc.stack[i]));
    }
    return g_cadl_sc_export_buf;
}

int32_t cadl_scene_import_state(const char *blob) {
    if (!blob || strncmp(blob, "CSC1|", 5) != 0) return 0;
    const char *p = blob + 5;
    int ticks = atoi(p);
    const char *p2 = strchr(p, '|');
    if (!p2) return 0;
    p2++;
    int depth = atoi(p2);
    const char *p3 = strchr(p2, '|');
    if (!p3) return 0;
    p3++;
    g_cadl_sc.tick_count = ticks;
    g_cadl_sc.depth = 0;
    if (depth <= 0 || *p3 == '\0') return 1;
    char tmp[256];
    strncpy(tmp, p3, sizeof(tmp) - 1);
    tmp[sizeof(tmp) - 1] = '\0';
    char *tok = tmp;
    while (tok && *tok && g_cadl_sc.depth < CADL_SC_MAX_STACK) {
        char *comma = strchr(tok, ',');
        if (comma) *comma = '\0';
        int32_t id = cadl_scene_find(tok);
        if (id < 0) id = cadl_scene_register(tok);
        if (id >= 0) g_cadl_sc.stack[g_cadl_sc.depth++] = id;
        tok = comma ? (comma + 1) : NULL;
    }
    return 1;
}

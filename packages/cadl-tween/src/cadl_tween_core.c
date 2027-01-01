/* cadl-tween C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <math.h>
#include <stdint.h>
#include <string.h>

#define CADL_TW_MAX_TL     32
#define CADL_TW_MAX_SEGS   16
#define CADL_TW_MAX_SPR    32
#define CADL_TW_MAX_CD     64
#ifndef CADL_PI
#define CADL_PI 3.14159265358979323846f
#endif

typedef struct {
    float from_v, to_v, duration;
    int32_t ease_kind;
} cadl_tw_seg_t;

typedef struct {
    int32_t active;
    int32_t loop;
    int32_t seg_count;
    int32_t cur_seg;
    float   seg_time;
    float   value;
    int32_t done;
    cadl_tw_seg_t segs[CADL_TW_MAX_SEGS];
} cadl_tw_tl_t;

typedef struct {
    int32_t active;
    float   val, vel, target;
    float   stiffness, damping;
} cadl_tw_spring_t;

typedef struct {
    char  name[48];
    float remaining;
} cadl_tw_cd_t;

static struct {
    cadl_tw_tl_t     tls[CADL_TW_MAX_TL];
    cadl_tw_spring_t springs[CADL_TW_MAX_SPR];
    float            hitstop_rem;
    int32_t          cd_count;
    cadl_tw_cd_t     cds[CADL_TW_MAX_CD];
} g_cadl_tw;

void cadl_tween_reset(void) {
    memset(&g_cadl_tw, 0, sizeof(g_cadl_tw));
}

float cadl_ease(int32_t kind, float t) {
    if (t <= 0.0f) return 0.0f;
    if (t >= 1.0f) return 1.0f;
    if (kind == 1) return t * t;
    if (kind == 2) return 1.0f - (1.0f - t) * (1.0f - t);
    if (kind == 3) {
        if (t < 0.5f) return 4.0f * t * t * t;
        float f = -2.0f * t + 2.0f;
        return 1.0f - (f * f * f) * 0.5f;
    }
    if (kind == 4) {
        float c1 = 1.70158f;
        float c3 = c1 + 1.0f;
        float u = t - 1.0f;
        return 1.0f + c3 * u * u * u + c1 * u * u;
    }
    if (kind == 5) {
        float c4 = (2.0f * CADL_PI) / 3.0f;
        return powf(2.0f, -10.0f * t) * sinf((t * 10.0f - 0.75f) * c4) + 1.0f;
    }
    if (kind == 6) {
        float n1 = 7.5625f, d1 = 2.75f;
        if (t < 1.0f / d1) return n1 * t * t;
        if (t < 2.0f / d1) { t -= 1.5f / d1; return n1 * t * t + 0.75f; }
        if (t < 2.5f / d1) { t -= 2.25f / d1; return n1 * t * t + 0.9375f; }
        t -= 2.625f / d1;
        return n1 * t * t + 0.984375f;
    }
    return t;
}

int32_t cadl_timeline_create(int32_t loop) {
    for (int32_t i = 0; i < CADL_TW_MAX_TL; i++) {
        if (!g_cadl_tw.tls[i].active) {
            memset(&g_cadl_tw.tls[i], 0, sizeof(cadl_tw_tl_t));
            g_cadl_tw.tls[i].active = 1;
            g_cadl_tw.tls[i].loop = loop ? 1 : 0;
            return i;
        }
    }
    return -1;
}

void cadl_timeline_add(int32_t tl, float from_v, float to_v, float duration, int32_t ease_kind) {
    if (tl < 0 || tl >= CADL_TW_MAX_TL || !g_cadl_tw.tls[tl].active) return;
    cadl_tw_tl_t *t = &g_cadl_tw.tls[tl];
    if (t->seg_count >= CADL_TW_MAX_SEGS) return;
    cadl_tw_seg_t *s = &t->segs[t->seg_count++];
    s->from_v = from_v;
    s->to_v = to_v;
    s->duration = duration > 1e-5f ? duration : 1e-5f;
    s->ease_kind = ease_kind;
    if (t->seg_count == 1) t->value = from_v;
}

void cadl_timeline_restart(int32_t tl) {
    if (tl < 0 || tl >= CADL_TW_MAX_TL || !g_cadl_tw.tls[tl].active) return;
    cadl_tw_tl_t *t = &g_cadl_tw.tls[tl];
    t->cur_seg = 0;
    t->seg_time = 0.0f;
    t->done = 0;
    if (t->seg_count > 0) t->value = t->segs[0].from_v;
}

void cadl_timeline_update(int32_t tl, float dt) {
    if (tl < 0 || tl >= CADL_TW_MAX_TL || !g_cadl_tw.tls[tl].active) return;
    cadl_tw_tl_t *t = &g_cadl_tw.tls[tl];
    if (t->seg_count == 0 || t->done || dt <= 0.0f) return;
    t->seg_time += dt;
    while (t->cur_seg < t->seg_count && t->seg_time >= t->segs[t->cur_seg].duration) {
        t->seg_time -= t->segs[t->cur_seg].duration;
        t->value = t->segs[t->cur_seg].to_v;
        t->cur_seg++;
        if (t->cur_seg >= t->seg_count) {
            if (t->loop) {
                t->cur_seg = 0;
            } else {
                t->done = 1;
                return;
            }
        }
    }
    cadl_tw_seg_t *s = &t->segs[t->cur_seg];
    float u = cadl_ease(s->ease_kind, t->seg_time / s->duration);
    t->value = s->from_v + (s->to_v - s->from_v) * u;
}

float cadl_timeline_value(int32_t tl) {
    return (tl >= 0 && tl < CADL_TW_MAX_TL) ? g_cadl_tw.tls[tl].value : 0.0f;
}

int32_t cadl_timeline_done(int32_t tl) {
    return (tl >= 0 && tl < CADL_TW_MAX_TL) ? g_cadl_tw.tls[tl].done : 1;
}

int32_t cadl_spring_create(float initial, float stiffness, float damping) {
    for (int32_t i = 0; i < CADL_TW_MAX_SPR; i++) {
        if (!g_cadl_tw.springs[i].active) {
            cadl_tw_spring_t *s = &g_cadl_tw.springs[i];
            s->active = 1;
            s->val = initial;
            s->target = initial;
            s->vel = 0.0f;
            s->stiffness = stiffness > 0.0f ? stiffness : 120.0f;
            s->damping = damping > 0.0f ? damping : 14.0f;
            return i;
        }
    }
    return -1;
}

void cadl_spring_set_target(int32_t sp, float target) {
    if (sp >= 0 && sp < CADL_TW_MAX_SPR && g_cadl_tw.springs[sp].active)
        g_cadl_tw.springs[sp].target = target;
}

void cadl_spring_impulse(int32_t sp, float vel_delta) {
    if (sp >= 0 && sp < CADL_TW_MAX_SPR && g_cadl_tw.springs[sp].active)
        g_cadl_tw.springs[sp].vel += vel_delta;
}

float cadl_spring_update(int32_t sp, float dt) {
    if (sp < 0 || sp >= CADL_TW_MAX_SPR || !g_cadl_tw.springs[sp].active) return 0.0f;
    cadl_tw_spring_t *s = &g_cadl_tw.springs[sp];
    if (dt <= 0.0f) return s->val;
    /* Semi-implicit Euler substepping for stability */
    int steps = (dt > 0.02f) ? 4 : 1;
    float h = dt / (float)steps;
    for (int i = 0; i < steps; i++) {
        float force = (s->target - s->val) * s->stiffness - s->vel * s->damping;
        s->vel += force * h;
        s->val += s->vel * h;
    }
    return s->val;
}

float cadl_spring_value(int32_t sp) {
    return (sp >= 0 && sp < CADL_TW_MAX_SPR) ? g_cadl_tw.springs[sp].val : 0.0f;
}

void cadl_hitstop_trigger(float duration_sec) {
    if (duration_sec > g_cadl_tw.hitstop_rem) g_cadl_tw.hitstop_rem = duration_sec;
}

float cadl_hitstop_filter_dt(float raw_dt) {
    if (raw_dt <= 0.0f) return 0.0f;
    if (g_cadl_tw.hitstop_rem > 0.0f) {
        g_cadl_tw.hitstop_rem -= raw_dt;
        if (g_cadl_tw.hitstop_rem < 0.0f) g_cadl_tw.hitstop_rem = 0.0f;
        return 0.0f;
    }
    return raw_dt;
}

int32_t cadl_hitstop_active(void) { return g_cadl_tw.hitstop_rem > 0.0f ? 1 : 0; }

void cadl_cooldown_start(const char *name, float duration_sec) {
    if (!name) return;
    for (int32_t i = 0; i < g_cadl_tw.cd_count; i++) {
        if (strcmp(g_cadl_tw.cds[i].name, name) == 0) {
            g_cadl_tw.cds[i].remaining = duration_sec > 0.0f ? duration_sec : 0.0f;
            return;
        }
    }
    if (g_cadl_tw.cd_count >= CADL_TW_MAX_CD) return;
    int32_t idx = g_cadl_tw.cd_count++;
    strncpy(g_cadl_tw.cds[idx].name, name, 47);
    g_cadl_tw.cds[idx].name[47] = '\0';
    g_cadl_tw.cds[idx].remaining = duration_sec > 0.0f ? duration_sec : 0.0f;
}

void cadl_cooldown_update_all(float dt) {
    if (dt <= 0.0f) return;
    for (int32_t i = 0; i < g_cadl_tw.cd_count; i++) {
        if (g_cadl_tw.cds[i].remaining > 0.0f) {
            g_cadl_tw.cds[i].remaining -= dt;
            if (g_cadl_tw.cds[i].remaining < 0.0f) g_cadl_tw.cds[i].remaining = 0.0f;
        }
    }
}

int32_t cadl_cooldown_ready(const char *name) {
    if (!name) return 1;
    for (int32_t i = 0; i < g_cadl_tw.cd_count; i++) {
        if (strcmp(g_cadl_tw.cds[i].name, name) == 0)
            return g_cadl_tw.cds[i].remaining <= 0.0f ? 1 : 0;
    }
    return 1;
}

float cadl_cooldown_remaining(const char *name) {
    if (!name) return 0.0f;
    for (int32_t i = 0; i < g_cadl_tw.cd_count; i++) {
        if (strcmp(g_cadl_tw.cds[i].name, name) == 0) return g_cadl_tw.cds[i].remaining;
    }
    return 0.0f;
}

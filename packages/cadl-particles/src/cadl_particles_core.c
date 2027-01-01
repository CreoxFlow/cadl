/* cadl-particles C99 SoA implementation (GCC/Clang/MSVC portable) */
#include <math.h>
#include <stdint.h>
#include <string.h>

#define CADL_PT_MAX_PARTICLES 16384
#define CADL_PT_MAX_EMITTERS  32

typedef struct {
    int32_t active;
    float px, py, pz;
    float vx, vy, vz, spread;
    float rate, accum;
    float life;
    float gravity_y, drag;
    float size0, size1;
    float c0[4], c1[4];
    float att_x, att_y, att_z, att_str;
} cadl_pt_emitter_t;

/* Structure-of-Arrays (SoA) particle storage for auto-vectorization */
static struct {
    int32_t count;
    uint32_t rng;
    float px[CADL_PT_MAX_PARTICLES];
    float py[CADL_PT_MAX_PARTICLES];
    float pz[CADL_PT_MAX_PARTICLES];
    float vx[CADL_PT_MAX_PARTICLES];
    float vy[CADL_PT_MAX_PARTICLES];
    float vz[CADL_PT_MAX_PARTICLES];
    float age[CADL_PT_MAX_PARTICLES];
    float life[CADL_PT_MAX_PARTICLES];
    float size[CADL_PT_MAX_PARTICLES];
    float r[CADL_PT_MAX_PARTICLES];
    float g[CADL_PT_MAX_PARTICLES];
    float b[CADL_PT_MAX_PARTICLES];
    float a[CADL_PT_MAX_PARTICLES];
    int32_t em_id[CADL_PT_MAX_PARTICLES];
    cadl_pt_emitter_t emitters[CADL_PT_MAX_EMITTERS];
} g_cadl_pt;

static float cadl_pt_randf(void) {
    uint32_t x = g_cadl_pt.rng ? g_cadl_pt.rng : 0x12345678u;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    g_cadl_pt.rng = x;
    return ((float)(x & 0xFFFFu) / 32767.5f) - 1.0f; /* [-1, 1] */
}

void cadl_pt_reset(void) {
    memset(&g_cadl_pt, 0, sizeof(g_cadl_pt));
    g_cadl_pt.rng = 0xCAFEBABEu;
}

int32_t cadl_pt_create_emitter(float x, float y, float z, float rate_per_sec, float life_sec) {
    for (int32_t i = 0; i < CADL_PT_MAX_EMITTERS; i++) {
        if (!g_cadl_pt.emitters[i].active) {
            cadl_pt_emitter_t *e = &g_cadl_pt.emitters[i];
            memset(e, 0, sizeof(*e));
            e->active = 1;
            e->px = x; e->py = y; e->pz = z;
            e->rate = rate_per_sec >= 0.0f ? rate_per_sec : 0.0f;
            e->life = life_sec > 0.01f ? life_sec : 1.0f;
            e->gravity_y = -9.81f;
            e->drag = 0.05f;
            e->size0 = 0.5f; e->size1 = 0.05f;
            e->c0[0] = 1.0f; e->c0[1] = 0.8f; e->c0[2] = 0.2f; e->c0[3] = 1.0f;
            e->c1[0] = 1.0f; e->c1[1] = 0.2f; e->c1[2] = 0.0f; e->c1[3] = 0.0f;
            return i;
        }
    }
    return -1;
}

void cadl_pt_set_pos(int32_t em, float x, float y, float z) {
    if (em >= 0 && em < CADL_PT_MAX_EMITTERS && g_cadl_pt.emitters[em].active) {
        g_cadl_pt.emitters[em].px = x; g_cadl_pt.emitters[em].py = y; g_cadl_pt.emitters[em].pz = z;
    }
}

void cadl_pt_set_velocity(int32_t em, float vx, float vy, float vz, float spread) {
    if (em >= 0 && em < CADL_PT_MAX_EMITTERS && g_cadl_pt.emitters[em].active) {
        g_cadl_pt.emitters[em].vx = vx; g_cadl_pt.emitters[em].vy = vy;
        g_cadl_pt.emitters[em].vz = vz; g_cadl_pt.emitters[em].spread = spread;
    }
}

void cadl_pt_set_forces(int32_t em, float gravity_y, float drag) {
    if (em >= 0 && em < CADL_PT_MAX_EMITTERS && g_cadl_pt.emitters[em].active) {
        g_cadl_pt.emitters[em].gravity_y = gravity_y;
        g_cadl_pt.emitters[em].drag = drag >= 0.0f ? drag : 0.0f;
    }
}

void cadl_pt_set_size_curve(int32_t em, float start_size, float end_size) {
    if (em >= 0 && em < CADL_PT_MAX_EMITTERS && g_cadl_pt.emitters[em].active) {
        g_cadl_pt.emitters[em].size0 = start_size;
        g_cadl_pt.emitters[em].size1 = end_size;
    }
}

void cadl_pt_set_color_curve(int32_t em, float r0, float g0, float b0, float a0,
                             float r1, float g1, float b1, float a1) {
    if (em >= 0 && em < CADL_PT_MAX_EMITTERS && g_cadl_pt.emitters[em].active) {
        cadl_pt_emitter_t *e = &g_cadl_pt.emitters[em];
        e->c0[0] = r0; e->c0[1] = g0; e->c0[2] = b0; e->c0[3] = a0;
        e->c1[0] = r1; e->c1[1] = g1; e->c1[2] = b1; e->c1[3] = a1;
    }
}

void cadl_pt_set_attractor(int32_t em, float ax, float ay, float az, float strength) {
    if (em >= 0 && em < CADL_PT_MAX_EMITTERS && g_cadl_pt.emitters[em].active) {
        cadl_pt_emitter_t *e = &g_cadl_pt.emitters[em];
        e->att_x = ax; e->att_y = ay; e->att_z = az; e->att_str = strength;
    }
}

static void cadl_pt_spawn_one(int32_t em) {
    if (g_cadl_pt.count >= CADL_PT_MAX_PARTICLES) return;
    cadl_pt_emitter_t *e = &g_cadl_pt.emitters[em];
    int32_t i = g_cadl_pt.count++;
    g_cadl_pt.px[i] = e->px;
    g_cadl_pt.py[i] = e->py;
    g_cadl_pt.pz[i] = e->pz;
    g_cadl_pt.vx[i] = e->vx + cadl_pt_randf() * e->spread;
    g_cadl_pt.vy[i] = e->vy + cadl_pt_randf() * e->spread;
    g_cadl_pt.vz[i] = e->vz + cadl_pt_randf() * e->spread;
    g_cadl_pt.age[i] = 0.0f;
    g_cadl_pt.life[i] = e->life;
    g_cadl_pt.size[i] = e->size0;
    g_cadl_pt.r[i] = e->c0[0];
    g_cadl_pt.g[i] = e->c0[1];
    g_cadl_pt.b[i] = e->c0[2];
    g_cadl_pt.a[i] = e->c0[3];
    g_cadl_pt.em_id[i] = em;
}

void cadl_pt_burst(int32_t em, int32_t count) {
    if (em < 0 || em >= CADL_PT_MAX_EMITTERS || !g_cadl_pt.emitters[em].active) return;
    for (int32_t i = 0; i < count; i++) cadl_pt_spawn_one(em);
}

void cadl_pt_step(float dt) {
    if (dt <= 0.0f) return;
    /* Continuous emission */
    for (int32_t em = 0; em < CADL_PT_MAX_EMITTERS; em++) {
        cadl_pt_emitter_t *e = &g_cadl_pt.emitters[em];
        if (!e->active || e->rate <= 0.0f) continue;
        e->accum += e->rate * dt;
        while (e->accum >= 1.0f) {
            cadl_pt_spawn_one(em);
            e->accum -= 1.0f;
        }
    }
    /* Update SoA arrays & compact dead particles with O(1) swap-remove */
    int32_t i = 0;
    while (i < g_cadl_pt.count) {
        g_cadl_pt.age[i] += dt;
        if (g_cadl_pt.age[i] >= g_cadl_pt.life[i]) {
            int32_t last = --g_cadl_pt.count;
            if (i != last) {
                g_cadl_pt.px[i] = g_cadl_pt.px[last];
                g_cadl_pt.py[i] = g_cadl_pt.py[last];
                g_cadl_pt.pz[i] = g_cadl_pt.pz[last];
                g_cadl_pt.vx[i] = g_cadl_pt.vx[last];
                g_cadl_pt.vy[i] = g_cadl_pt.vy[last];
                g_cadl_pt.vz[i] = g_cadl_pt.vz[last];
                g_cadl_pt.age[i] = g_cadl_pt.age[last];
                g_cadl_pt.life[i] = g_cadl_pt.life[last];
                g_cadl_pt.size[i] = g_cadl_pt.size[last];
                g_cadl_pt.r[i] = g_cadl_pt.r[last];
                g_cadl_pt.g[i] = g_cadl_pt.g[last];
                g_cadl_pt.b[i] = g_cadl_pt.b[last];
                g_cadl_pt.a[i] = g_cadl_pt.a[last];
                g_cadl_pt.em_id[i] = g_cadl_pt.em_id[last];
            }
            continue;
        }
        cadl_pt_emitter_t *e = &g_cadl_pt.emitters[g_cadl_pt.em_id[i]];
        float damp = 1.0f - e->drag * dt;
        if (damp < 0.0f) damp = 0.0f;
        g_cadl_pt.vy[i] += e->gravity_y * dt;
        if (e->att_str != 0.0f) {
            float dx = e->att_x - g_cadl_pt.px[i];
            float dy = e->att_y - g_cadl_pt.py[i];
            float dz = e->att_z - g_cadl_pt.pz[i];
            float d2 = dx*dx + dy*dy + dz*dz + 0.25f;
            float inv = e->att_str * dt / sqrtf(d2);
            g_cadl_pt.vx[i] += dx * inv;
            g_cadl_pt.vy[i] += dy * inv;
            g_cadl_pt.vz[i] += dz * inv;
        }
        g_cadl_pt.vx[i] *= damp;
        g_cadl_pt.vy[i] *= damp;
        g_cadl_pt.vz[i] *= damp;
        g_cadl_pt.px[i] += g_cadl_pt.vx[i] * dt;
        g_cadl_pt.py[i] += g_cadl_pt.vy[i] * dt;
        g_cadl_pt.pz[i] += g_cadl_pt.vz[i] * dt;

        float t = g_cadl_pt.age[i] / g_cadl_pt.life[i];
        g_cadl_pt.size[i] = e->size0 + (e->size1 - e->size0) * t;
        g_cadl_pt.r[i] = e->c0[0] + (e->c1[0] - e->c0[0]) * t;
        g_cadl_pt.g[i] = e->c0[1] + (e->c1[1] - e->c0[1]) * t;
        g_cadl_pt.b[i] = e->c0[2] + (e->c1[2] - e->c0[2]) * t;
        g_cadl_pt.a[i] = e->c0[3] + (e->c1[3] - e->c0[3]) * t;
        i++;
    }
}

int32_t cadl_pt_alive_count(void) { return g_cadl_pt.count; }
float cadl_pt_x(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.px[idx] : 0.0f; }
float cadl_pt_y(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.py[idx] : 0.0f; }
float cadl_pt_z(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.pz[idx] : 0.0f; }
float cadl_pt_size(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.size[idx] : 0.0f; }
float cadl_pt_alpha(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.a[idx] : 0.0f; }
float cadl_pt_r(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.r[idx] : 0.0f; }
float cadl_pt_g(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.g[idx] : 0.0f; }
float cadl_pt_b(int32_t idx) { return (idx >= 0 && idx < g_cadl_pt.count) ? g_cadl_pt.b[idx] : 0.0f; }

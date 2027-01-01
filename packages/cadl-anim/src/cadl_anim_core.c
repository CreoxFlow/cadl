/* cadl-anim C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <math.h>
#include <stdint.h>
#include <string.h>

#define CADL_AN_MAX_SM       16
#define CADL_AN_MAX_STATES   16
#define CADL_AN_MAX_SKEL     8
#define CADL_AN_MAX_JOINTS   64
#define CADL_AN_MAX_SLOTS    4
#define CADL_AN_MAX_FABRIK   8
#define CADL_AN_MAX_CHAIN    16

typedef struct {
    char    name[32];
    int32_t start_frame;
    int32_t frame_count;
    float   fps;
    int32_t loop;
} cadl_an_state_t;

typedef struct {
    int32_t active;
    int32_t cols, rows;
    int32_t state_count;
    int32_t cur_state;
    float   timer;
    int32_t cur_frame;
    int32_t finished;
    cadl_an_state_t states[CADL_AN_MAX_STATES];
} cadl_an_sm_t;

typedef struct {
    int32_t active;
    int32_t joint_count;
    float   poses[CADL_AN_MAX_SLOTS][CADL_AN_MAX_JOINTS][3];
    float   out_pose[CADL_AN_MAX_JOINTS][3];
} cadl_an_skel_t;

typedef struct {
    int32_t active;
    int32_t count;
    float   pts[CADL_AN_MAX_CHAIN][3];
    float   lens[CADL_AN_MAX_CHAIN];
} cadl_an_fabrik_t;

static struct {
    cadl_an_sm_t     sms[CADL_AN_MAX_SM];
    cadl_an_skel_t   skels[CADL_AN_MAX_SKEL];
    cadl_an_fabrik_t chains[CADL_AN_MAX_FABRIK];
    float            ik2_mid[3];
    float            ik2_end[3];
} g_cadl_an;

void cadl_anim_reset(void) {
    memset(&g_cadl_an, 0, sizeof(g_cadl_an));
}

int32_t cadl_anim_sprite_create(int32_t sheet_cols, int32_t sheet_rows) {
    for (int32_t i = 0; i < CADL_AN_MAX_SM; i++) {
        if (!g_cadl_an.sms[i].active) {
            memset(&g_cadl_an.sms[i], 0, sizeof(cadl_an_sm_t));
            g_cadl_an.sms[i].active = 1;
            g_cadl_an.sms[i].cols = sheet_cols > 0 ? sheet_cols : 1;
            g_cadl_an.sms[i].rows = sheet_rows > 0 ? sheet_rows : 1;
            g_cadl_an.sms[i].cur_state = -1;
            return i;
        }
    }
    return -1;
}

int32_t cadl_anim_sprite_add_state(int32_t sm, const char *name, int32_t start_frame,
                                   int32_t frame_count, float fps, int32_t loop) {
    if (sm < 0 || sm >= CADL_AN_MAX_SM || !g_cadl_an.sms[sm].active || !name) return -1;
    cadl_an_sm_t *m = &g_cadl_an.sms[sm];
    if (m->state_count >= CADL_AN_MAX_STATES) return -1;
    int32_t idx = m->state_count++;
    strncpy(m->states[idx].name, name, 31);
    m->states[idx].name[31] = '\0';
    m->states[idx].start_frame = start_frame;
    m->states[idx].frame_count = frame_count > 0 ? frame_count : 1;
    m->states[idx].fps = fps > 0.01f ? fps : 12.0f;
    m->states[idx].loop = loop ? 1 : 0;
    if (m->cur_state < 0) {
        m->cur_state = idx;
        m->cur_frame = start_frame;
    }
    return idx;
}

void cadl_anim_sprite_play(int32_t sm, const char *name) {
    if (sm < 0 || sm >= CADL_AN_MAX_SM || !g_cadl_an.sms[sm].active || !name) return;
    cadl_an_sm_t *m = &g_cadl_an.sms[sm];
    for (int32_t i = 0; i < m->state_count; i++) {
        if (strcmp(m->states[i].name, name) == 0) {
            if (m->cur_state != i) {
                m->cur_state = i;
                m->timer = 0.0f;
                m->cur_frame = m->states[i].start_frame;
                m->finished = 0;
            }
            return;
        }
    }
}

void cadl_anim_sprite_update(int32_t sm, float dt) {
    if (sm < 0 || sm >= CADL_AN_MAX_SM || !g_cadl_an.sms[sm].active) return;
    cadl_an_sm_t *m = &g_cadl_an.sms[sm];
    if (m->cur_state < 0 || dt <= 0.0f) return;
    cadl_an_state_t *st = &m->states[m->cur_state];
    m->timer += dt;
    int32_t step = (int32_t)(m->timer * st->fps);
    if (st->loop) {
        m->cur_frame = st->start_frame + (step % st->frame_count);
        m->finished = 0;
    } else {
        if (step >= st->frame_count - 1) {
            m->cur_frame = st->start_frame + st->frame_count - 1;
            m->finished = 1;
        } else {
            m->cur_frame = st->start_frame + step;
            m->finished = 0;
        }
    }
}

int32_t cadl_anim_sprite_frame(int32_t sm) {
    return (sm >= 0 && sm < CADL_AN_MAX_SM) ? g_cadl_an.sms[sm].cur_frame : 0;
}
int32_t cadl_anim_sprite_finished(int32_t sm) {
    return (sm >= 0 && sm < CADL_AN_MAX_SM) ? g_cadl_an.sms[sm].finished : 0;
}
float cadl_anim_sprite_u0(int32_t sm) {
    if (sm < 0 || sm >= CADL_AN_MAX_SM || !g_cadl_an.sms[sm].active) return 0.0f;
    cadl_an_sm_t *m = &g_cadl_an.sms[sm];
    return (float)(m->cur_frame % m->cols) / (float)m->cols;
}
float cadl_anim_sprite_v0(int32_t sm) {
    if (sm < 0 || sm >= CADL_AN_MAX_SM || !g_cadl_an.sms[sm].active) return 0.0f;
    cadl_an_sm_t *m = &g_cadl_an.sms[sm];
    return (float)(m->cur_frame / m->cols) / (float)m->rows;
}
float cadl_anim_sprite_u1(int32_t sm) {
    if (sm < 0 || sm >= CADL_AN_MAX_SM || !g_cadl_an.sms[sm].active) return 1.0f;
    return cadl_anim_sprite_u0(sm) + (1.0f / (float)g_cadl_an.sms[sm].cols);
}
float cadl_anim_sprite_v1(int32_t sm) {
    if (sm < 0 || sm >= CADL_AN_MAX_SM || !g_cadl_an.sms[sm].active) return 1.0f;
    return cadl_anim_sprite_v0(sm) + (1.0f / (float)g_cadl_an.sms[sm].rows);
}

/* 3D Skeletal Pose Blending */
int32_t cadl_anim_skel_create(int32_t joint_count) {
    if (joint_count <= 0 || joint_count > CADL_AN_MAX_JOINTS) return -1;
    for (int32_t i = 0; i < CADL_AN_MAX_SKEL; i++) {
        if (!g_cadl_an.skels[i].active) {
            memset(&g_cadl_an.skels[i], 0, sizeof(cadl_an_skel_t));
            g_cadl_an.skels[i].active = 1;
            g_cadl_an.skels[i].joint_count = joint_count;
            return i;
        }
    }
    return -1;
}

void cadl_anim_skel_set_pose(int32_t sk, int32_t slot, int32_t joint, float x, float y, float z) {
    if (sk < 0 || sk >= CADL_AN_MAX_SKEL || !g_cadl_an.skels[sk].active) return;
    if (slot < 0 || slot >= CADL_AN_MAX_SLOTS || joint < 0 || joint >= g_cadl_an.skels[sk].joint_count) return;
    g_cadl_an.skels[sk].poses[slot][joint][0] = x;
    g_cadl_an.skels[sk].poses[slot][joint][1] = y;
    g_cadl_an.skels[sk].poses[slot][joint][2] = z;
}

void cadl_anim_skel_blend(int32_t sk, int32_t slot_a, int32_t slot_b, float weight) {
    if (sk < 0 || sk >= CADL_AN_MAX_SKEL || !g_cadl_an.skels[sk].active) return;
    if (slot_a < 0 || slot_a >= CADL_AN_MAX_SLOTS || slot_b < 0 || slot_b >= CADL_AN_MAX_SLOTS) return;
    if (weight < 0.0f) weight = 0.0f;
    if (weight > 1.0f) weight = 1.0f;
    cadl_an_skel_t *s = &g_cadl_an.skels[sk];
    float inv = 1.0f - weight;
    for (int32_t j = 0; j < s->joint_count; j++) {
        for (int k = 0; k < 3; k++) {
            s->out_pose[j][k] = s->poses[slot_a][j][k] * inv + s->poses[slot_b][j][k] * weight;
        }
    }
}

float cadl_anim_skel_out_x(int32_t sk, int32_t j) {
    return (sk >= 0 && sk < CADL_AN_MAX_SKEL && j >= 0 && j < CADL_AN_MAX_JOINTS) ? g_cadl_an.skels[sk].out_pose[j][0] : 0.0f;
}
float cadl_anim_skel_out_y(int32_t sk, int32_t j) {
    return (sk >= 0 && sk < CADL_AN_MAX_SKEL && j >= 0 && j < CADL_AN_MAX_JOINTS) ? g_cadl_an.skels[sk].out_pose[j][1] : 0.0f;
}
float cadl_anim_skel_out_z(int32_t sk, int32_t j) {
    return (sk >= 0 && sk < CADL_AN_MAX_SKEL && j >= 0 && j < CADL_AN_MAX_JOINTS) ? g_cadl_an.skels[sk].out_pose[j][2] : 0.0f;
}

/* 2-Bone Analytical IK (Law of Cosines) */
void cadl_anim_ik2_solve(float rx, float ry, float rz,
                         float len1, float len2,
                         float tx, float ty, float tz,
                         float px, float py, float pz) {
    float dx = tx - rx, dy = ty - ry, dz = tz - rz;
    float d = sqrtf(dx*dx + dy*dy + dz*dz);
    float max_reach = len1 + len2 - 1e-4f;
    float min_reach = fabsf(len1 - len2) + 1e-4f;
    if (d < 1e-5f) { dx = 1.0f; dy = 0.0f; dz = 0.0f; d = 1.0f; }
    float dirx = dx / d, diry = dy / d, dirz = dz / d;
    float cd = d;
    if (cd > max_reach) cd = max_reach;
    if (cd < min_reach) cd = min_reach;

    float cos_a = (len1*len1 + cd*cd - len2*len2) / (2.0f * len1 * cd);
    if (cos_a > 1.0f) cos_a = 1.0f;
    if (cos_a < -1.0f) cos_a = -1.0f;
    float sin_a = sqrtf(1.0f - cos_a * cos_a);

    /* Orthogonalize pole vector against root->target direction */
    float pvx = px - rx, pvy = py - ry, pvz = pz - rz;
    float dot = pvx*dirx + pvy*diry + pvz*dirz;
    pvx -= dirx * dot; pvy -= diry * dot; pvz -= dirz * dot;
    float pl = sqrtf(pvx*pvx + pvy*pvy + pvz*pvz);
    if (pl < 1e-5f) { pvx = 0.0f; pvy = 1.0f; pvz = 0.0f; pl = 1.0f; }
    pvx /= pl; pvy /= pl; pvz /= pl;

    g_cadl_an.ik2_mid[0] = rx + (dirx * cos_a + pvx * sin_a) * len1;
    g_cadl_an.ik2_mid[1] = ry + (diry * cos_a + pvy * sin_a) * len1;
    g_cadl_an.ik2_mid[2] = rz + (dirz * cos_a + pvz * sin_a) * len1;

    g_cadl_an.ik2_end[0] = rx + dirx * cd;
    g_cadl_an.ik2_end[1] = ry + diry * cd;
    g_cadl_an.ik2_end[2] = rz + dirz * cd;
}

float cadl_anim_ik2_mid_x(void) { return g_cadl_an.ik2_mid[0]; }
float cadl_anim_ik2_mid_y(void) { return g_cadl_an.ik2_mid[1]; }
float cadl_anim_ik2_mid_z(void) { return g_cadl_an.ik2_mid[2]; }
float cadl_anim_ik2_end_x(void) { return g_cadl_an.ik2_end[0]; }
float cadl_anim_ik2_end_y(void) { return g_cadl_an.ik2_end[1]; }
float cadl_anim_ik2_end_z(void) { return g_cadl_an.ik2_end[2]; }

/* FABRIK Multi-Joint IK Solver */
static float cadl_an_dist3(const float *a, const float *b) {
    float dx = a[0]-b[0], dy = a[1]-b[1], dz = a[2]-b[2];
    return sqrtf(dx*dx + dy*dy + dz*dz);
}

int32_t cadl_anim_fabrik_create(int32_t joint_count) {
    if (joint_count < 2 || joint_count > CADL_AN_MAX_CHAIN) return -1;
    for (int32_t i = 0; i < CADL_AN_MAX_FABRIK; i++) {
        if (!g_cadl_an.chains[i].active) {
            memset(&g_cadl_an.chains[i], 0, sizeof(cadl_an_fabrik_t));
            g_cadl_an.chains[i].active = 1;
            g_cadl_an.chains[i].count = joint_count;
            return i;
        }
    }
    return -1;
}

void cadl_anim_fabrik_set_joint(int32_t ch, int32_t idx, float x, float y, float z) {
    if (ch < 0 || ch >= CADL_AN_MAX_FABRIK || !g_cadl_an.chains[ch].active) return;
    if (idx < 0 || idx >= g_cadl_an.chains[ch].count) return;
    g_cadl_an.chains[ch].pts[idx][0] = x;
    g_cadl_an.chains[ch].pts[idx][1] = y;
    g_cadl_an.chains[ch].pts[idx][2] = z;
}

int32_t cadl_anim_fabrik_solve(int32_t ch, float tx, float ty, float tz, int32_t max_iters, float tol) {
    if (ch < 0 || ch >= CADL_AN_MAX_FABRIK || !g_cadl_an.chains[ch].active) return 0;
    cadl_an_fabrik_t *c = &g_cadl_an.chains[ch];
    int32_t n = c->count;
    float root[3] = { c->pts[0][0], c->pts[0][1], c->pts[0][2] };
    float tgt[3] = { tx, ty, tz };
    float total_len = 0.0f;
    for (int32_t i = 0; i < n - 1; i++) {
        c->lens[i] = cadl_an_dist3(c->pts[i], c->pts[i + 1]);
        total_len += c->lens[i];
    }
    float dist_rt = cadl_an_dist3(root, tgt);
    if (dist_rt >= total_len) {
        for (int32_t i = 0; i < n - 1; i++) {
            float r = cadl_an_dist3(c->pts[i], tgt);
            float lam = r > 1e-6f ? (c->lens[i] / r) : 0.0f;
            for (int k = 0; k < 3; k++)
                c->pts[i + 1][k] = (1.0f - lam) * c->pts[i][k] + lam * tgt[k];
        }
        return 1;
    }
    if (max_iters < 1) max_iters = 10;
    if (tol < 1e-4f) tol = 1e-3f;
    int32_t iter = 0;
    for (; iter < max_iters; iter++) {
        if (cadl_an_dist3(c->pts[n - 1], tgt) <= tol) break;
        /* Backward reaching */
        for (int k = 0; k < 3; k++) c->pts[n - 1][k] = tgt[k];
        for (int32_t i = n - 2; i >= 0; i--) {
            float r = cadl_an_dist3(c->pts[i + 1], c->pts[i]);
            float lam = r > 1e-6f ? (c->lens[i] / r) : 0.0f;
            for (int k = 0; k < 3; k++)
                c->pts[i][k] = (1.0f - lam) * c->pts[i + 1][k] + lam * c->pts[i][k];
        }
        /* Forward reaching */
        for (int k = 0; k < 3; k++) c->pts[0][k] = root[k];
        for (int32_t i = 0; i < n - 1; i++) {
            float r = cadl_an_dist3(c->pts[i + 1], c->pts[i]);
            float lam = r > 1e-6f ? (c->lens[i] / r) : 0.0f;
            for (int k = 0; k < 3; k++)
                c->pts[i + 1][k] = (1.0f - lam) * c->pts[i][k] + lam * c->pts[i + 1][k];
        }
    }
    return iter + 1;
}

float cadl_anim_fabrik_x(int32_t ch, int32_t idx) {
    return (ch >= 0 && ch < CADL_AN_MAX_FABRIK && idx >= 0 && idx < CADL_AN_MAX_CHAIN) ? g_cadl_an.chains[ch].pts[idx][0] : 0.0f;
}
float cadl_anim_fabrik_y(int32_t ch, int32_t idx) {
    return (ch >= 0 && ch < CADL_AN_MAX_FABRIK && idx >= 0 && idx < CADL_AN_MAX_CHAIN) ? g_cadl_an.chains[ch].pts[idx][1] : 0.0f;
}
float cadl_anim_fabrik_z(int32_t ch, int32_t idx) {
    return (ch >= 0 && ch < CADL_AN_MAX_FABRIK && idx >= 0 && idx < CADL_AN_MAX_CHAIN) ? g_cadl_an.chains[ch].pts[idx][2] : 0.0f;
}

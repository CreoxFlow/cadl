/* cadl-camera C99 implementation (GCC/Clang/MSVC portable) */
#include <math.h>
#include <stdint.h>
#include <string.h>

#define CADL_CAM_MAX 16
#ifndef CADL_PI
#define CADL_PI 3.14159265358979323846f
#endif

typedef struct {
    int32_t active;
    int32_t mode; /* 0=2D_FOLLOW, 1=3D_FPS, 2=3D_ORBIT, 3=3D_TOPDOWN */
    float fov_deg, aspect, near_z, far_z;
    float px, py, pz;
    float tx, ty, tz;
    float smooth_tx, smooth_ty, smooth_tz;
    float yaw, pitch;
    float orbit_dist;
    float damping;
    float zoom;
    float trauma;
    float shake_max;
    float shake_decay;
    float shake_time;
    float shake_ox, shake_oy;
    float fx, fy, fz; /* forward */
    float rx, ry, rz; /* right */
    float ux, uy, uz; /* up */
    float vp[16];     /* column-major VP matrix */
    float planes[6][4];
} cadl_cam_t;

static cadl_cam_t g_cadl_cams[CADL_CAM_MAX];
static float g_cadl_ray_o[3];
static float g_cadl_ray_d[3];

void cadl_cam_reset(void) {
    memset(g_cadl_cams, 0, sizeof(g_cadl_cams));
}

int32_t cadl_cam_create(int32_t mode, float fov_deg, float aspect, float near_z, float far_z) {
    for (int32_t i = 0; i < CADL_CAM_MAX; i++) {
        if (!g_cadl_cams[i].active) {
            cadl_cam_t *c = &g_cadl_cams[i];
            memset(c, 0, sizeof(*c));
            c->active = 1;
            c->mode = mode;
            c->fov_deg = fov_deg > 1.0f ? fov_deg : 60.0f;
            c->aspect = aspect > 0.01f ? aspect : 16.0f / 9.0f;
            c->near_z = near_z > 0.001f ? near_z : 0.1f;
            c->far_z = far_z > c->near_z + 0.1f ? far_z : 1000.0f;
            c->orbit_dist = 8.0f;
            c->damping = 10.0f;
            c->zoom = 1.0f;
            c->shake_max = 0.5f;
            c->shake_decay = 1.5f;
            c->fz = -1.0f;
            c->rx = 1.0f;
            c->uy = 1.0f;
            return i;
        }
    }
    return -1;
}

void cadl_cam_set_pos(int32_t id, float x, float y, float z) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    g_cadl_cams[id].px = x; g_cadl_cams[id].py = y; g_cadl_cams[id].pz = z;
}

void cadl_cam_set_target(int32_t id, float x, float y, float z) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    g_cadl_cams[id].tx = x; g_cadl_cams[id].ty = y; g_cadl_cams[id].tz = z;
}

void cadl_cam_set_angles(int32_t id, float yaw_rad, float pitch_rad) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    if (pitch_rad > 1.55f) pitch_rad = 1.55f;
    if (pitch_rad < -1.55f) pitch_rad = -1.55f;
    g_cadl_cams[id].yaw = yaw_rad;
    g_cadl_cams[id].pitch = pitch_rad;
}

void cadl_cam_look_delta(int32_t id, float dyaw, float dpitch) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    cadl_cam_set_angles(id, g_cadl_cams[id].yaw + dyaw, g_cadl_cams[id].pitch + dpitch);
}

void cadl_cam_set_orbit(int32_t id, float distance, float yaw_rad, float pitch_rad) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    g_cadl_cams[id].orbit_dist = distance > 0.2f ? distance : 0.2f;
    cadl_cam_set_angles(id, yaw_rad, pitch_rad);
}

void cadl_cam_set_damping(int32_t id, float smoothing) {
    if (id >= 0 && id < CADL_CAM_MAX && g_cadl_cams[id].active)
        g_cadl_cams[id].damping = smoothing >= 0.0f ? smoothing : 0.0f;
}

void cadl_cam_set_zoom(int32_t id, float zoom) {
    if (id >= 0 && id < CADL_CAM_MAX && g_cadl_cams[id].active)
        g_cadl_cams[id].zoom = zoom > 0.05f ? zoom : 0.05f;
}

void cadl_cam_add_trauma(int32_t id, float trauma) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    g_cadl_cams[id].trauma += trauma;
    if (g_cadl_cams[id].trauma > 1.0f) g_cadl_cams[id].trauma = 1.0f;
    if (g_cadl_cams[id].trauma < 0.0f) g_cadl_cams[id].trauma = 0.0f;
}

void cadl_cam_set_shake_params(int32_t id, float max_offset, float decay_rate) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    g_cadl_cams[id].shake_max = max_offset;
    g_cadl_cams[id].shake_decay = decay_rate;
}

static void cadl_cam_norm3(float *x, float *y, float *z) {
    float l = sqrtf((*x)*(*x) + (*y)*(*y) + (*z)*(*z));
    if (l > 1e-6f) { *x /= l; *y /= l; *z /= l; }
}

static void cadl_cam_mul4(const float *a, const float *b, float *out) {
    for (int col = 0; col < 4; col++) {
        for (int row = 0; row < 4; row++) {
            float s = 0.0f;
            for (int k = 0; k < 4; k++) s += a[k*4 + row] * b[col*4 + k];
            out[col*4 + row] = s;
        }
    }
}

static void cadl_cam_extract_planes(cadl_cam_t *c) {
    const float *m = c->vp;
    /* Row i of column-major matrix m is (m[0+i], m[4+i], m[8+i], m[12+i]) */
    float r0[4] = { m[0], m[4], m[8],  m[12] };
    float r1[4] = { m[1], m[5], m[9],  m[13] };
    float r2[4] = { m[2], m[6], m[10], m[14] };
    float r3[4] = { m[3], m[7], m[11], m[15] };
    for (int k = 0; k < 4; k++) {
        c->planes[0][k] = r3[k] + r0[k]; /* Left */
        c->planes[1][k] = r3[k] - r0[k]; /* Right */
        c->planes[2][k] = r3[k] + r1[k]; /* Bottom */
        c->planes[3][k] = r3[k] - r1[k]; /* Top */
        c->planes[4][k] = r3[k] + r2[k]; /* Near */
        c->planes[5][k] = r3[k] - r2[k]; /* Far */
    }
    for (int p = 0; p < 6; p++) {
        float l = sqrtf(c->planes[p][0]*c->planes[p][0] + c->planes[p][1]*c->planes[p][1] + c->planes[p][2]*c->planes[p][2]);
        if (l > 1e-6f) {
            c->planes[p][0] /= l; c->planes[p][1] /= l; c->planes[p][2] /= l; c->planes[p][3] /= l;
        }
    }
}

void cadl_cam_update(int32_t id, float dt) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    cadl_cam_t *c = &g_cadl_cams[id];
    if (dt < 0.0f) dt = 0.0f;

    float alpha = (c->damping <= 0.0f || dt <= 0.0f) ? 1.0f : (1.0f - expf(-c->damping * dt));

    /* Trauma decay & quadratic screen shake */
    c->shake_time += dt;
    float shake = c->trauma * c->trauma;
    c->shake_ox = shake * c->shake_max * sinf(c->shake_time * 47.3f + 0.5f);
    c->shake_oy = shake * c->shake_max * cosf(c->shake_time * 53.7f + 1.1f);
    c->trauma -= c->shake_decay * dt;
    if (c->trauma < 0.0f) c->trauma = 0.0f;

    if (c->mode == 0) {
        /* 2D Follow */
        c->px += (c->tx - c->px) * alpha;
        c->py += (c->ty - c->py) * alpha;
        c->fx = 0.0f; c->fy = 0.0f; c->fz = -1.0f;
        c->rx = 1.0f; c->ry = 0.0f; c->rz = 0.0f;
        c->ux = 0.0f; c->uy = 1.0f; c->uz = 0.0f;
    } else if (c->mode == 1) {
        /* 3D FPS */
        float cp = cosf(c->pitch);
        c->fx = sinf(c->yaw) * cp;
        c->fy = sinf(c->pitch);
        c->fz = -cosf(c->yaw) * cp;
        cadl_cam_norm3(&c->fx, &c->fy, &c->fz);
    } else if (c->mode == 2) {
        /* 3D Orbit */
        c->smooth_tx += (c->tx - c->smooth_tx) * alpha;
        c->smooth_ty += (c->ty - c->smooth_ty) * alpha;
        c->smooth_tz += (c->tz - c->smooth_tz) * alpha;
        float cp = cosf(c->pitch);
        float ox = sinf(c->yaw) * cp * c->orbit_dist;
        float oy = sinf(c->pitch) * c->orbit_dist;
        float oz = cosf(c->yaw) * cp * c->orbit_dist;
        c->px = c->smooth_tx + ox;
        c->py = c->smooth_ty + oy;
        c->pz = c->smooth_tz + oz;
        c->fx = c->smooth_tx - c->px;
        c->fy = c->smooth_ty - c->py;
        c->fz = c->smooth_tz - c->pz;
        cadl_cam_norm3(&c->fx, &c->fy, &c->fz);
    } else {
        /* 3D Top-Down */
        c->smooth_tx += (c->tx - c->smooth_tx) * alpha;
        c->smooth_ty += (c->ty - c->smooth_ty) * alpha;
        c->smooth_tz += (c->tz - c->smooth_tz) * alpha;
        c->px = c->smooth_tx;
        c->py = c->smooth_ty + c->orbit_dist;
        c->pz = c->smooth_tz + c->orbit_dist * 0.6f;
        c->fx = c->smooth_tx - c->px;
        c->fy = c->smooth_ty - c->py;
        c->fz = c->smooth_tz - c->pz;
        cadl_cam_norm3(&c->fx, &c->fy, &c->fz);
    }

    if (c->mode != 0) {
        /* Right = normalize(cross(forward, worldUp(0,1,0))) */
        c->rx = -c->fz; c->ry = 0.0f; c->rz = c->fx;
        if (fabsf(c->rx) < 1e-5f && fabsf(c->rz) < 1e-5f) { c->rx = 1.0f; c->rz = 0.0f; }
        cadl_cam_norm3(&c->rx, &c->ry, &c->rz);
        /* Up = cross(right, forward) */
        c->ux = c->ry * c->fz - c->rz * c->fy;
        c->uy = c->rz * c->fx - c->rx * c->fz;
        c->uz = c->rx * c->fy - c->ry * c->fx;
        cadl_cam_norm3(&c->ux, &c->uy, &c->uz);
    }

    /* Build View Matrix (column-major) */
    float ex = c->px + c->rx * c->shake_ox + c->ux * c->shake_oy;
    float ey = c->py + c->ry * c->shake_ox + c->uy * c->shake_oy;
    float ez = c->pz + c->rz * c->shake_ox + c->uz * c->shake_oy;
    float view[16] = {
        c->rx,  c->ux,  -c->fx, 0.0f,
        c->ry,  c->uy,  -c->fy, 0.0f,
        c->rz,  c->uz,  -c->fz, 0.0f,
        -(c->rx*ex + c->ry*ey + c->rz*ez),
        -(c->ux*ex + c->uy*ey + c->uz*ez),
         (c->fx*ex + c->fy*ey + c->fz*ez),
        1.0f
    };

    /* Build Perspective Projection (column-major) */
    float f = 1.0f / tanf((c->fov_deg * 0.5f) * (CADL_PI / 180.0f));
    float nf = 1.0f / (c->near_z - c->far_z);
    float proj[16] = {0};
    proj[0] = f / c->aspect;
    proj[5] = f;
    proj[10] = (c->far_z + c->near_z) * nf;
    proj[11] = -1.0f;
    proj[14] = (2.0f * c->far_z * c->near_z) * nf;

    cadl_cam_mul4(proj, view, c->vp);
    cadl_cam_extract_planes(c);
}

float cadl_cam_pos_x(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].px : 0.0f; }
float cadl_cam_pos_y(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].py : 0.0f; }
float cadl_cam_pos_z(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].pz : 0.0f; }
float cadl_cam_fwd_x(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].fx : 0.0f; }
float cadl_cam_fwd_y(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].fy : 0.0f; }
float cadl_cam_fwd_z(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].fz : -1.0f; }
float cadl_cam_shake_offset_x(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].shake_ox : 0.0f; }
float cadl_cam_shake_offset_y(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].shake_oy : 0.0f; }
float cadl_cam_trauma(int32_t id) { return (id >= 0 && id < CADL_CAM_MAX) ? g_cadl_cams[id].trauma : 0.0f; }

int32_t cadl_cam_sphere_in_frustum(int32_t id, float cx, float cy, float cz, float radius) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return 0;
    cadl_cam_t *c = &g_cadl_cams[id];
    for (int p = 0; p < 6; p++) {
        float dist = c->planes[p][0]*cx + c->planes[p][1]*cy + c->planes[p][2]*cz + c->planes[p][3];
        if (dist < -radius) return 0;
    }
    return 1;
}

int32_t cadl_cam_aabb_in_frustum(int32_t id, float min_x, float min_y, float min_z, float max_x, float max_y, float max_z) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return 0;
    cadl_cam_t *c = &g_cadl_cams[id];
    for (int p = 0; p < 6; p++) {
        float px = c->planes[p][0] >= 0.0f ? max_x : min_x;
        float py = c->planes[p][1] >= 0.0f ? max_y : min_y;
        float pz = c->planes[p][2] >= 0.0f ? max_z : min_z;
        if (c->planes[p][0]*px + c->planes[p][1]*py + c->planes[p][2]*pz + c->planes[p][3] < 0.0f)
            return 0;
    }
    return 1;
}

void cadl_cam_screen_ray(int32_t id, float sx, float sy, float vw, float vh) {
    if (id < 0 || id >= CADL_CAM_MAX || !g_cadl_cams[id].active) return;
    cadl_cam_t *c = &g_cadl_cams[id];
    float ndc_x = (vw > 0.0f) ? ((2.0f * sx) / vw - 1.0f) : 0.0f;
    float ndc_y = (vh > 0.0f) ? (1.0f - (2.0f * sy) / vh) : 0.0f;
    float tan_half = tanf((c->fov_deg * 0.5f) * (CADL_PI / 180.0f));
    float hx = ndc_x * c->aspect * tan_half;
    float hy = ndc_y * tan_half;
    g_cadl_ray_o[0] = c->px;
    g_cadl_ray_o[1] = c->py;
    g_cadl_ray_o[2] = c->pz;
    g_cadl_ray_d[0] = c->fx + c->rx * hx + c->ux * hy;
    g_cadl_ray_d[1] = c->fy + c->ry * hx + c->uy * hy;
    g_cadl_ray_d[2] = c->fz + c->rz * hx + c->uz * hy;
    cadl_cam_norm3(&g_cadl_ray_d[0], &g_cadl_ray_d[1], &g_cadl_ray_d[2]);
}

float cadl_cam_ray_ox(void) { return g_cadl_ray_o[0]; }
float cadl_cam_ray_oy(void) { return g_cadl_ray_o[1]; }
float cadl_cam_ray_oz(void) { return g_cadl_ray_o[2]; }
float cadl_cam_ray_dx(void) { return g_cadl_ray_d[0]; }
float cadl_cam_ray_dy(void) { return g_cadl_ray_d[1]; }
float cadl_cam_ray_dz(void) { return g_cadl_ray_d[2]; }

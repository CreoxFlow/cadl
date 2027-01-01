/* CADL v16C Official Package: cadl-physics implementation (ISO C99 / MSVC-clean) */
#ifndef CADL_PHYSICS_CORE_IMPL_DONE
#define CADL_PHYSICS_CORE_IMPL_DONE

#include <math.h>
#include <stdint.h>
#include <string.h>

#define CADL_PHYS_MAX_WORLDS 16
#define CADL_PHYS_MAX_BODIES 512

typedef struct {
    int in_use;
    int is_dynamic;
    int is_sensor;
    float x, y;
    float vx, vy;
    float hw, hh;
    float restitution;
    int32_t sensor_hits;
} CadlBody2D;

typedef struct {
    int in_use;
    float gx, gy;
    int32_t body_count;
    float last_ray_dist;
    CadlBody2D bodies[CADL_PHYS_MAX_BODIES];
} CadlWorld2D;

typedef struct {
    int in_use;
    int is_dynamic;
    float x, y, z;
    float vx, vy, vz;
    float hx, hy, hz;
    float restitution;
} CadlBody3D;

typedef struct {
    int in_use;
    float gx, gy, gz;
    int32_t body_count;
    float last_ray_dist;
    CadlBody3D bodies[CADL_PHYS_MAX_BODIES];
} CadlWorld3D;

static CadlWorld2D g_cadl_w2d[CADL_PHYS_MAX_WORLDS];
static CadlWorld3D g_cadl_w3d[CADL_PHYS_MAX_WORLDS];

/* --- 2D Implementation --- */
int32_t cadl_phys2d_world_create(float gx, float gy) {
    for (int32_t i = 1; i < CADL_PHYS_MAX_WORLDS; i++) {
        if (!g_cadl_w2d[i].in_use) {
            memset(&g_cadl_w2d[i], 0, sizeof(CadlWorld2D));
            g_cadl_w2d[i].in_use = 1;
            g_cadl_w2d[i].gx = gx;
            g_cadl_w2d[i].gy = gy;
            return i;
        }
    }
    return -1;
}

void cadl_phys2d_world_destroy(int32_t wid) {
    if (wid > 0 && wid < CADL_PHYS_MAX_WORLDS) g_cadl_w2d[wid].in_use = 0;
}

int32_t cadl_phys2d_body_create(int32_t wid, int32_t is_dynamic, int32_t is_sensor,
                                float x, float y, float half_w, float half_h, float restitution) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w2d[wid].in_use) return -1;
    CadlWorld2D *w = &g_cadl_w2d[wid];
    if (w->body_count + 1 >= CADL_PHYS_MAX_BODIES) return -1;
    int32_t id = ++w->body_count;
    CadlBody2D *b = &w->bodies[id];
    memset(b, 0, sizeof(CadlBody2D));
    b->in_use = 1;
    b->is_dynamic = is_dynamic;
    b->is_sensor = is_sensor;
    b->x = x; b->y = y;
    b->hw = half_w; b->hh = half_h;
    b->restitution = restitution;
    return id;
}

void cadl_phys2d_body_set_vel(int32_t wid, int32_t bid, float vx, float vy) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w2d[wid].body_count) return;
    g_cadl_w2d[wid].bodies[bid].vx = vx;
    g_cadl_w2d[wid].bodies[bid].vy = vy;
}

void cadl_phys2d_body_apply_impulse(int32_t wid, int32_t bid, float ix, float iy) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w2d[wid].body_count) return;
    g_cadl_w2d[wid].bodies[bid].vx += ix;
    g_cadl_w2d[wid].bodies[bid].vy += iy;
}

float cadl_phys2d_body_x(int32_t wid, int32_t bid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w2d[wid].body_count) return 0.0f;
    return g_cadl_w2d[wid].bodies[bid].x;
}
float cadl_phys2d_body_y(int32_t wid, int32_t bid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w2d[wid].body_count) return 0.0f;
    return g_cadl_w2d[wid].bodies[bid].y;
}
float cadl_phys2d_body_vy(int32_t wid, int32_t bid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w2d[wid].body_count) return 0.0f;
    return g_cadl_w2d[wid].bodies[bid].vy;
}

int32_t cadl_phys2d_world_step(int32_t wid, float dt, int32_t substeps) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w2d[wid].in_use) return 0;
    CadlWorld2D *w = &g_cadl_w2d[wid];
    if (substeps < 1) substeps = 1;
    float h = dt / (float)substeps;
    int32_t contacts = 0;

    for (int32_t i = 1; i <= w->body_count; i++) w->bodies[i].sensor_hits = 0;

    for (int32_t s = 0; s < substeps; s++) {
        for (int32_t i = 1; i <= w->body_count; i++) {
            CadlBody2D *b = &w->bodies[i];
            if (!b->in_use || !b->is_dynamic) continue;
            b->vx += w->gx * h;
            b->vy += w->gy * h;
            b->x += b->vx * h;
            b->y += b->vy * h;
        }
        for (int32_t i = 1; i <= w->body_count; i++) {
            for (int32_t j = i + 1; j <= w->body_count; j++) {
                CadlBody2D *a = &w->bodies[i];
                CadlBody2D *b = &w->bodies[j];
                if (!a->in_use || !b->in_use) continue;
                float ox = (a->hw + b->hw) - fabsf(a->x - b->x);
                float oy = (a->hh + b->hh) - fabsf(a->y - b->y);
                if (ox > 0.0f && oy > 0.0f) {
                    if (a->is_sensor || b->is_sensor) {
                        if (a->is_sensor) a->sensor_hits++;
                        if (b->is_sensor) b->sensor_hits++;
                        continue;
                    }
                    contacts++;
                    float e = (a->restitution > b->restitution) ? a->restitution : b->restitution;
                    if (oy <= ox) {
                        float dir = (a->y >= b->y) ? 1.0f : -1.0f;
                        if (a->is_dynamic && !b->is_dynamic) {
                            a->y += dir * oy;
                            if (a->vy * dir < 0.0f) a->vy = -a->vy * e;
                        } else if (!a->is_dynamic && b->is_dynamic) {
                            b->y -= dir * oy;
                            if (b->vy * (-dir) < 0.0f) b->vy = -b->vy * e;
                        } else if (a->is_dynamic && b->is_dynamic) {
                            a->y += dir * oy * 0.5f;
                            b->y -= dir * oy * 0.5f;
                            float rv = a->vy - b->vy;
                            if (rv * dir < 0.0f) {
                                float imp = -(1.0f + e) * rv * 0.5f;
                                a->vy += imp; b->vy -= imp;
                            }
                        }
                    } else {
                        float dir = (a->x >= b->x) ? 1.0f : -1.0f;
                        if (a->is_dynamic && !b->is_dynamic) {
                            a->x += dir * ox;
                            if (a->vx * dir < 0.0f) a->vx = -a->vx * e;
                        } else if (!a->is_dynamic && b->is_dynamic) {
                            b->x -= dir * ox;
                            if (b->vx * (-dir) < 0.0f) b->vx = -b->vx * e;
                        }
                    }
                }
            }
        }
    }
    return contacts;
}

int32_t cadl_phys2d_sensor_overlaps(int32_t wid, int32_t sid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || sid <= 0 || sid > g_cadl_w2d[wid].body_count) return 0;
    return g_cadl_w2d[wid].bodies[sid].sensor_hits;
}

int32_t cadl_phys2d_raycast(int32_t wid, float ox, float oy, float dx, float dy, float max_dist) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w2d[wid].in_use) return -1;
    CadlWorld2D *w = &g_cadl_w2d[wid];
    float len = sqrtf(dx * dx + dy * dy);
    if (len < 1e-6f) return -1;
    dx /= len; dy /= len;
    int32_t best_id = -1;
    float best_t = max_dist;

    for (int32_t i = 1; i <= w->body_count; i++) {
        CadlBody2D *b = &w->bodies[i];
        if (!b->in_use || b->is_sensor) continue;
        float minx = b->x - b->hw, maxx = b->x + b->hw;
        float miny = b->y - b->hh, maxy = b->y + b->hh;
        float tmin = 0.0f, tmax = best_t;
        if (fabsf(dx) < 1e-6f) {
            if (ox < minx || ox > maxx) continue;
        } else {
            float t1 = (minx - ox) / dx, t2 = (maxx - ox) / dx;
            if (t1 > t2) { float tmp = t1; t1 = t2; t2 = tmp; }
            if (t1 > tmin) tmin = t1;
            if (t2 < tmax) tmax = t2;
        }
        if (fabsf(dy) < 1e-6f) {
            if (oy < miny || oy > maxy) continue;
        } else {
            float t1 = (miny - oy) / dy, t2 = (maxy - oy) / dy;
            if (t1 > t2) { float tmp = t1; t1 = t2; t2 = tmp; }
            if (t1 > tmin) tmin = t1;
            if (t2 < tmax) tmax = t2;
        }
        if (tmax >= tmin && tmin >= 0.0f && tmin < best_t) {
            best_t = tmin;
            best_id = i;
        }
    }
    w->last_ray_dist = (best_id > 0) ? best_t : -1.0f;
    return best_id;
}

float cadl_phys2d_raycast_hit_dist(int32_t wid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w2d[wid].in_use) return -1.0f;
    return g_cadl_w2d[wid].last_ray_dist;
}

/* --- 3D Implementation (JoltC-compatible) --- */
int32_t cadl_phys3d_world_create(float gx, float gy, float gz) {
    for (int32_t i = 1; i < CADL_PHYS_MAX_WORLDS; i++) {
        if (!g_cadl_w3d[i].in_use) {
            memset(&g_cadl_w3d[i], 0, sizeof(CadlWorld3D));
            g_cadl_w3d[i].in_use = 1;
            g_cadl_w3d[i].gx = gx; g_cadl_w3d[i].gy = gy; g_cadl_w3d[i].gz = gz;
            return i;
        }
    }
    return -1;
}

void cadl_phys3d_world_destroy(int32_t wid) {
    if (wid > 0 && wid < CADL_PHYS_MAX_WORLDS) g_cadl_w3d[wid].in_use = 0;
}

int32_t cadl_phys3d_body_create_box(int32_t wid, int32_t is_dynamic,
                                    float x, float y, float z, float hx, float hy, float hz, float restitution) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w3d[wid].in_use) return -1;
    CadlWorld3D *w = &g_cadl_w3d[wid];
    if (w->body_count + 1 >= CADL_PHYS_MAX_BODIES) return -1;
    int32_t id = ++w->body_count;
    CadlBody3D *b = &w->bodies[id];
    memset(b, 0, sizeof(CadlBody3D));
    b->in_use = 1; b->is_dynamic = is_dynamic;
    b->x = x; b->y = y; b->z = z;
    b->hx = hx; b->hy = hy; b->hz = hz;
    b->restitution = restitution;
    return id;
}

float cadl_phys3d_body_x(int32_t wid, int32_t bid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w3d[wid].body_count) return 0.0f;
    return g_cadl_w3d[wid].bodies[bid].x;
}
float cadl_phys3d_body_y(int32_t wid, int32_t bid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w3d[wid].body_count) return 0.0f;
    return g_cadl_w3d[wid].bodies[bid].y;
}
float cadl_phys3d_body_z(int32_t wid, int32_t bid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || bid <= 0 || bid > g_cadl_w3d[wid].body_count) return 0.0f;
    return g_cadl_w3d[wid].bodies[bid].z;
}

void cadl_phys3d_world_step(int32_t wid, float dt, int32_t substeps) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w3d[wid].in_use) return;
    CadlWorld3D *w = &g_cadl_w3d[wid];
    if (substeps < 1) substeps = 1;
    float h = dt / (float)substeps;
    for (int32_t s = 0; s < substeps; s++) {
        for (int32_t i = 1; i <= w->body_count; i++) {
            CadlBody3D *b = &w->bodies[i];
            if (!b->in_use || !b->is_dynamic) continue;
            b->vx += w->gx * h; b->vy += w->gy * h; b->vz += w->gz * h;
            b->x += b->vx * h; b->y += b->vy * h; b->z += b->vz * h;
        }
        for (int32_t i = 1; i <= w->body_count; i++) {
            for (int32_t j = i + 1; j <= w->body_count; j++) {
                CadlBody3D *a = &w->bodies[i];
                CadlBody3D *b = &w->bodies[j];
                if (!a->in_use || !b->in_use) continue;
                float ox = (a->hx + b->hx) - fabsf(a->x - b->x);
                float oy = (a->hy + b->hy) - fabsf(a->y - b->y);
                float oz = (a->hz + b->hz) - fabsf(a->z - b->z);
                if (ox > 0.0f && oy > 0.0f && oz > 0.0f) {
                    float e = (a->restitution > b->restitution) ? a->restitution : b->restitution;
                    float dir = (a->y >= b->y) ? 1.0f : -1.0f;
                    if (a->is_dynamic && !b->is_dynamic) {
                        a->y += dir * oy;
                        if (a->vy * dir < 0.0f) a->vy = -a->vy * e;
                    } else if (!a->is_dynamic && b->is_dynamic) {
                        b->y -= dir * oy;
                        if (b->vy * (-dir) < 0.0f) b->vy = -b->vy * e;
                    }
                }
            }
        }
    }
}

int32_t cadl_phys3d_raycast(int32_t wid, float ox, float oy, float oz,
                            float dx, float dy, float dz, float max_dist) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w3d[wid].in_use) return -1;
    CadlWorld3D *w = &g_cadl_w3d[wid];
    float len = sqrtf(dx * dx + dy * dy + dz * dz);
    if (len < 1e-6f) return -1;
    dx /= len; dy /= len; dz /= len;
    int32_t best_id = -1;
    float best_t = max_dist;
    for (int32_t i = 1; i <= w->body_count; i++) {
        CadlBody3D *b = &w->bodies[i];
        if (!b->in_use) continue;
        float tmin = 0.0f, tmax = best_t;
        float orig[3] = { ox, oy, oz };
        float dir[3]  = { dx, dy, dz };
        float bmin[3] = { b->x - b->hx, b->y - b->hy, b->z - b->hz };
        float bmax[3] = { b->x + b->hx, b->y + b->hy, b->z + b->hz };
        int hit = 1;
        for (int a = 0; a < 3; a++) {
            if (fabsf(dir[a]) < 1e-6f) {
                if (orig[a] < bmin[a] || orig[a] > bmax[a]) { hit = 0; break; }
            } else {
                float t1 = (bmin[a] - orig[a]) / dir[a];
                float t2 = (bmax[a] - orig[a]) / dir[a];
                if (t1 > t2) { float tmp = t1; t1 = t2; t2 = tmp; }
                if (t1 > tmin) tmin = t1;
                if (t2 < tmax) tmax = t2;
            }
        }
        if (hit && tmax >= tmin && tmin >= 0.0f && tmin < best_t) {
            best_t = tmin;
            best_id = i;
        }
    }
    w->last_ray_dist = (best_id > 0) ? best_t : -1.0f;
    return best_id;
}

float cadl_phys3d_raycast_hit_dist(int32_t wid) {
    if (wid <= 0 || wid >= CADL_PHYS_MAX_WORLDS || !g_cadl_w3d[wid].in_use) return -1.0f;
    return g_cadl_w3d[wid].last_ray_dist;
}

#endif /* CADL_PHYSICS_CORE_IMPL_DONE */

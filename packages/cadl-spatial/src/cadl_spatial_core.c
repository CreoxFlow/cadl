/* cadl-spatial C99 implementation (GCC/Clang/MSVC portable) */
#include <math.h>
#include <stdint.h>
#include <string.h>

#define CADL_SP_HASH_BUCKETS 1024
#define CADL_SP_MAX_ITEMS    4096
#define CADL_SP_MAX_HITS     1024
#define CADL_SP_QT_MAX_NODES 512
#define CADL_SP_QT_CAP       8
#define CADL_SP_BVH_MAX_OBJS 2048
#define CADL_SP_BVH_MAX_NOD  4096

typedef struct { int32_t id; float x, y; int32_t next; } cadl_sp_hitem_t;

typedef struct {
    float min_x, min_y, max_x, max_y;
    int32_t count;
    int32_t ids[CADL_SP_QT_CAP];
    float   xs[CADL_SP_QT_CAP], ys[CADL_SP_QT_CAP];
    int32_t child[4];
} cadl_sp_qtnode_t;

typedef struct {
    int32_t id;
    float mn[3], mx[3], cen[3];
} cadl_sp_bvhobj_t;

typedef struct {
    float mn[3], mx[3];
    int32_t left, right; /* if left < 0, leaf with start = -left - 1, count = right */
} cadl_sp_bvhnode_t;

static struct {
    /* Spatial hash */
    float           cell_size;
    int32_t         buckets[CADL_SP_HASH_BUCKETS];
    int32_t         hcount;
    cadl_sp_hitem_t hitems[CADL_SP_MAX_ITEMS];

    /* Quadtree */
    int32_t          qt_count;
    cadl_sp_qtnode_t qt[CADL_SP_QT_MAX_NODES];

    /* 3D BVH */
    int32_t           bvh_obj_count;
    cadl_sp_bvhobj_t  bvh_objs[CADL_SP_BVH_MAX_OBJS];
    int32_t           bvh_node_count;
    cadl_sp_bvhnode_t bvh_nodes[CADL_SP_BVH_MAX_NOD];
    float             ray_hit_dist;

    /* Shared hits */
    int32_t hit_count;
    int32_t hits[CADL_SP_MAX_HITS];
} g_cadl_sp;

void cadl_sp_reset(void) {
    memset(&g_cadl_sp, 0, sizeof(g_cadl_sp));
    g_cadl_sp.cell_size = 4.0f;
    for (int32_t i = 0; i < CADL_SP_HASH_BUCKETS; i++) g_cadl_sp.buckets[i] = -1;
}

static uint32_t cadl_sp_cell_hash(int32_t cx, int32_t cy) {
    uint32_t h = (uint32_t)cx * 73856093u ^ (uint32_t)cy * 19349663u;
    return h & (CADL_SP_HASH_BUCKETS - 1u);
}

void cadl_sp_hash_init(float cell_size) {
    g_cadl_sp.cell_size = cell_size > 0.01f ? cell_size : 1.0f;
    cadl_sp_hash_clear();
}

void cadl_sp_hash_clear(void) {
    g_cadl_sp.hcount = 0;
    for (int32_t i = 0; i < CADL_SP_HASH_BUCKETS; i++) g_cadl_sp.buckets[i] = -1;
}

void cadl_sp_hash_insert(int32_t entity_id, float x, float y) {
    if (g_cadl_sp.hcount >= CADL_SP_MAX_ITEMS) return;
    int32_t cx = (int32_t)floorf(x / g_cadl_sp.cell_size);
    int32_t cy = (int32_t)floorf(y / g_cadl_sp.cell_size);
    uint32_t b = cadl_sp_cell_hash(cx, cy);
    int32_t idx = g_cadl_sp.hcount++;
    g_cadl_sp.hitems[idx].id = entity_id;
    g_cadl_sp.hitems[idx].x = x;
    g_cadl_sp.hitems[idx].y = y;
    g_cadl_sp.hitems[idx].next = g_cadl_sp.buckets[b];
    g_cadl_sp.buckets[b] = idx;
}

int32_t cadl_sp_hash_query_radius(float cx, float cy, float radius) {
    g_cadl_sp.hit_count = 0;
    float r2 = radius * radius;
    int32_t min_x = (int32_t)floorf((cx - radius) / g_cadl_sp.cell_size);
    int32_t max_x = (int32_t)floorf((cx + radius) / g_cadl_sp.cell_size);
    int32_t min_y = (int32_t)floorf((cy - radius) / g_cadl_sp.cell_size);
    int32_t max_y = (int32_t)floorf((cy + radius) / g_cadl_sp.cell_size);
    for (int32_t gy = min_y; gy <= max_y; gy++) {
        for (int32_t gx = min_x; gx <= max_x; gx++) {
            int32_t cur = g_cadl_sp.buckets[cadl_sp_cell_hash(gx, gy)];
            while (cur >= 0) {
                cadl_sp_hitem_t *it = &g_cadl_sp.hitems[cur];
                float dx = it->x - cx, dy = it->y - cy;
                if (dx*dx + dy*dy <= r2 && g_cadl_sp.hit_count < CADL_SP_MAX_HITS) {
                    /* Avoid duplicates if hash buckets collide across cells */
                    int dup = 0;
                    for (int32_t k = 0; k < g_cadl_sp.hit_count; k++)
                        if (g_cadl_sp.hits[k] == it->id) { dup = 1; break; }
                    if (!dup) g_cadl_sp.hits[g_cadl_sp.hit_count++] = it->id;
                }
                cur = it->next;
            }
        }
    }
    return g_cadl_sp.hit_count;
}

/* 2D Quadtree */
static int32_t cadl_sp_qt_alloc(float x0, float y0, float x1, float y1) {
    if (g_cadl_sp.qt_count >= CADL_SP_QT_MAX_NODES) return -1;
    int32_t idx = g_cadl_sp.qt_count++;
    cadl_sp_qtnode_t *n = &g_cadl_sp.qt[idx];
    n->min_x = x0; n->min_y = y0; n->max_x = x1; n->max_y = y1;
    n->count = 0;
    n->child[0] = n->child[1] = n->child[2] = n->child[3] = -1;
    return idx;
}

void cadl_sp_qt_init(float min_x, float min_y, float max_x, float max_y) {
    g_cadl_sp.qt_count = 0;
    cadl_sp_qt_alloc(min_x, min_y, max_x, max_y);
}

static void cadl_sp_qt_ins_rec(int32_t ni, int32_t id, float x, float y) {
    if (ni < 0) return;
    cadl_sp_qtnode_t *n = &g_cadl_sp.qt[ni];
    if (x < n->min_x || x > n->max_x || y < n->min_y || y > n->max_y) return;
    if (n->child[0] < 0 && n->count < CADL_SP_QT_CAP) {
        n->ids[n->count] = id; n->xs[n->count] = x; n->ys[n->count] = y;
        n->count++;
        return;
    }
    if (n->child[0] < 0) {
        if (g_cadl_sp.qt_count + 4 > CADL_SP_QT_MAX_NODES) return;
        float mx = (n->min_x + n->max_x) * 0.5f, my = (n->min_y + n->max_y) * 0.5f;
        n->child[0] = cadl_sp_qt_alloc(n->min_x, n->min_y, mx, my);
        n->child[1] = cadl_sp_qt_alloc(mx, n->min_y, n->max_x, my);
        n->child[2] = cadl_sp_qt_alloc(n->min_x, my, mx, n->max_y);
        n->child[3] = cadl_sp_qt_alloc(mx, my, n->max_x, n->max_y);
        for (int32_t i = 0; i < n->count; i++) {
            int c = (n->xs[i] >= mx ? 1 : 0) | (n->ys[i] >= my ? 2 : 0);
            cadl_sp_qt_ins_rec(n->child[c], n->ids[i], n->xs[i], n->ys[i]);
        }
        n->count = 0;
    }
    {
        float mx = (n->min_x + n->max_x) * 0.5f, my = (n->min_y + n->max_y) * 0.5f;
        int c = (x >= mx ? 1 : 0) | (y >= my ? 2 : 0);
        cadl_sp_qt_ins_rec(n->child[c], id, x, y);
    }
}

void cadl_sp_qt_insert(int32_t entity_id, float x, float y) {
    if (g_cadl_sp.qt_count > 0) cadl_sp_qt_ins_rec(0, entity_id, x, y);
}

static void cadl_sp_qt_qry_rec(int32_t ni, float x0, float y0, float x1, float y1) {
    if (ni < 0) return;
    cadl_sp_qtnode_t *n = &g_cadl_sp.qt[ni];
    if (n->max_x < x0 || n->min_x > x1 || n->max_y < y0 || n->min_y > y1) return;
    for (int32_t i = 0; i < n->count; i++) {
        if (n->xs[i] >= x0 && n->xs[i] <= x1 && n->ys[i] >= y0 && n->ys[i] <= y1) {
            if (g_cadl_sp.hit_count < CADL_SP_MAX_HITS) g_cadl_sp.hits[g_cadl_sp.hit_count++] = n->ids[i];
        }
    }
    if (n->child[0] >= 0) {
        for (int c = 0; c < 4; c++) cadl_sp_qt_qry_rec(n->child[c], x0, y0, x1, y1);
    }
}

int32_t cadl_sp_qt_query_aabb(float min_x, float min_y, float max_x, float max_y) {
    g_cadl_sp.hit_count = 0;
    if (g_cadl_sp.qt_count > 0) cadl_sp_qt_qry_rec(0, min_x, min_y, max_x, max_y);
    return g_cadl_sp.hit_count;
}

/* 3D BVH */
void cadl_sp_bvh_clear(void) {
    g_cadl_sp.bvh_obj_count = 0;
    g_cadl_sp.bvh_node_count = 0;
}

void cadl_sp_bvh_add_aabb(int32_t entity_id, float min_x, float min_y, float min_z,
                          float max_x, float max_y, float max_z) {
    if (g_cadl_sp.bvh_obj_count >= CADL_SP_BVH_MAX_OBJS) return;
    cadl_sp_bvhobj_t *o = &g_cadl_sp.bvh_objs[g_cadl_sp.bvh_obj_count++];
    o->id = entity_id;
    o->mn[0] = min_x; o->mn[1] = min_y; o->mn[2] = min_z;
    o->mx[0] = max_x; o->mx[1] = max_y; o->mx[2] = max_z;
    o->cen[0] = 0.5f * (min_x + max_x);
    o->cen[1] = 0.5f * (min_y + max_y);
    o->cen[2] = 0.5f * (min_z + max_z);
}

static int32_t cadl_sp_bvh_build_rec(int32_t start, int32_t count) {
    if (g_cadl_sp.bvh_node_count >= CADL_SP_BVH_MAX_NOD) return -1;
    int32_t ni = g_cadl_sp.bvh_node_count++;
    cadl_sp_bvhnode_t *nd = &g_cadl_sp.bvh_nodes[ni];
    for (int k = 0; k < 3; k++) { nd->mn[k] = 1e30f; nd->mx[k] = -1e30f; }
    for (int32_t i = start; i < start + count; i++) {
        for (int k = 0; k < 3; k++) {
            if (g_cadl_sp.bvh_objs[i].mn[k] < nd->mn[k]) nd->mn[k] = g_cadl_sp.bvh_objs[i].mn[k];
            if (g_cadl_sp.bvh_objs[i].mx[k] > nd->mx[k]) nd->mx[k] = g_cadl_sp.bvh_objs[i].mx[k];
        }
    }
    if (count <= 4) {
        nd->left = -start - 1;
        nd->right = count;
        return ni;
    }
    int axis = 0;
    float ext0 = nd->mx[0] - nd->mn[0], ext1 = nd->mx[1] - nd->mn[1], ext2 = nd->mx[2] - nd->mn[2];
    if (ext1 > ext0 && ext1 >= ext2) axis = 1;
    else if (ext2 > ext0 && ext2 > ext1) axis = 2;
    float mid = 0.5f * (nd->mn[axis] + nd->mx[axis]);
    int32_t i = start, j = start + count - 1;
    while (i <= j) {
        if (g_cadl_sp.bvh_objs[i].cen[axis] < mid) { i++; }
        else {
            cadl_sp_bvhobj_t tmp = g_cadl_sp.bvh_objs[i];
            g_cadl_sp.bvh_objs[i] = g_cadl_sp.bvh_objs[j];
            g_cadl_sp.bvh_objs[j] = tmp;
            j--;
        }
    }
    int32_t lcount = i - start;
    if (lcount == 0 || lcount == count) lcount = count / 2;
    nd->left = cadl_sp_bvh_build_rec(start, lcount);
    nd->right = cadl_sp_bvh_build_rec(start + lcount, count - lcount);
    return ni;
}

void cadl_sp_bvh_build(void) {
    g_cadl_sp.bvh_node_count = 0;
    if (g_cadl_sp.bvh_obj_count > 0) cadl_sp_bvh_build_rec(0, g_cadl_sp.bvh_obj_count);
}

static int cadl_sp_aabb_sphere(const float *mn, const float *mx, float cx, float cy, float cz, float r2) {
    float c[3] = {cx, cy, cz}, d2 = 0.0f;
    for (int k = 0; k < 3; k++) {
        if (c[k] < mn[k]) { float d = mn[k] - c[k]; d2 += d * d; }
        else if (c[k] > mx[k]) { float d = c[k] - mx[k]; d2 += d * d; }
    }
    return d2 <= r2;
}

static void cadl_sp_bvh_sph_rec(int32_t ni, float cx, float cy, float cz, float r2) {
    if (ni < 0) return;
    cadl_sp_bvhnode_t *nd = &g_cadl_sp.bvh_nodes[ni];
    if (!cadl_sp_aabb_sphere(nd->mn, nd->mx, cx, cy, cz, r2)) return;
    if (nd->left < 0) {
        int32_t start = -nd->left - 1;
        for (int32_t i = start; i < start + nd->right; i++) {
            cadl_sp_bvhobj_t *o = &g_cadl_sp.bvh_objs[i];
            if (cadl_sp_aabb_sphere(o->mn, o->mx, cx, cy, cz, r2) && g_cadl_sp.hit_count < CADL_SP_MAX_HITS)
                g_cadl_sp.hits[g_cadl_sp.hit_count++] = o->id;
        }
        return;
    }
    cadl_sp_bvh_sph_rec(nd->left, cx, cy, cz, r2);
    cadl_sp_bvh_sph_rec(nd->right, cx, cy, cz, r2);
}

int32_t cadl_sp_bvh_query_sphere(float cx, float cy, float cz, float radius) {
    g_cadl_sp.hit_count = 0;
    if (g_cadl_sp.bvh_node_count > 0) cadl_sp_bvh_sph_rec(0, cx, cy, cz, radius * radius);
    return g_cadl_sp.hit_count;
}

static int cadl_sp_ray_aabb(const float *mn, const float *mx, const float *o, const float *d, float max_t, float *out_t) {
    float tmin = 0.0f, tmax = max_t;
    for (int k = 0; k < 3; k++) {
        if (fabsf(d[k]) < 1e-6f) {
            if (o[k] < mn[k] || o[k] > mx[k]) return 0;
        } else {
            float inv = 1.0f / d[k];
            float t0 = (mn[k] - o[k]) * inv, t1 = (mx[k] - o[k]) * inv;
            if (t0 > t1) { float tmp = t0; t0 = t1; t1 = tmp; }
            if (t0 > tmin) tmin = t0;
            if (t1 < tmax) tmax = t1;
            if (tmax < tmin) return 0;
        }
    }
    *out_t = tmin;
    return 1;
}

static void cadl_sp_bvh_ray_rec(int32_t ni, const float *o, const float *d, float *best_t, int32_t *best_id) {
    if (ni < 0) return;
    cadl_sp_bvhnode_t *nd = &g_cadl_sp.bvh_nodes[ni];
    float nt = 0.0f;
    if (!cadl_sp_ray_aabb(nd->mn, nd->mx, o, d, *best_t, &nt)) return;
    if (nd->left < 0) {
        int32_t start = -nd->left - 1;
        for (int32_t i = start; i < start + nd->right; i++) {
            float ot = 0.0f;
            if (cadl_sp_ray_aabb(g_cadl_sp.bvh_objs[i].mn, g_cadl_sp.bvh_objs[i].mx, o, d, *best_t, &ot)) {
                if (ot < *best_t) { *best_t = ot; *best_id = g_cadl_sp.bvh_objs[i].id; }
            }
        }
        return;
    }
    cadl_sp_bvh_ray_rec(nd->left, o, d, best_t, best_id);
    cadl_sp_bvh_ray_rec(nd->right, o, d, best_t, best_id);
}

int32_t cadl_sp_bvh_raycast(float ox, float oy, float oz, float dx, float dy, float dz, float max_dist) {
    float o[3] = {ox, oy, oz}, d[3] = {dx, dy, dz};
    float best_t = max_dist;
    int32_t best_id = -1;
    if (g_cadl_sp.bvh_node_count > 0) cadl_sp_bvh_ray_rec(0, o, d, &best_t, &best_id);
    g_cadl_sp.ray_hit_dist = best_id >= 0 ? best_t : -1.0f;
    return best_id;
}

float cadl_sp_bvh_ray_hit_dist(void) { return g_cadl_sp.ray_hit_dist; }
int32_t cadl_sp_hit_count(void) { return g_cadl_sp.hit_count; }
int32_t cadl_sp_hit_id(int32_t i) { return (i >= 0 && i < g_cadl_sp.hit_count) ? g_cadl_sp.hits[i] : -1; }

/* cadl-ai C99 implementation (GCC/Clang/MSVC portable) */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define CADL_AI_MAX_GRIDS   4
#define CADL_AI_MAX_CELLS   4096
#define CADL_AI_MAX_PATH    512
#define CADL_AI_MAX_BTS     16
#define CADL_AI_MAX_BTNODES 64
#define CADL_AI_MAX_CHILD   8

typedef struct {
    int32_t active;
    int32_t w, h;
    uint8_t solid[CADL_AI_MAX_CELLS];
    int32_t flow_dist[CADL_AI_MAX_CELLS];
    float   flow_dx[CADL_AI_MAX_CELLS];
    float   flow_dy[CADL_AI_MAX_CELLS];
} cadl_ai_grid_t;

typedef struct {
    int32_t kind; /* 0=LEAF, 1=SEQUENCE, 2=SELECTOR, 3=INVERTER */
    int32_t leaf_status;
    int32_t child_count;
    int32_t children[CADL_AI_MAX_CHILD];
} cadl_ai_btnode_t;

typedef struct {
    int32_t active;
    int32_t count;
    cadl_ai_btnode_t nodes[CADL_AI_MAX_BTNODES];
} cadl_ai_bt_t;

static struct {
    cadl_ai_grid_t grids[CADL_AI_MAX_GRIDS];
    int32_t path_len;
    int32_t path_x[CADL_AI_MAX_PATH];
    int32_t path_y[CADL_AI_MAX_PATH];
    float   steer_x, steer_y;
    cadl_ai_bt_t bts[CADL_AI_MAX_BTS];
} g_cadl_ai;

void cadl_ai_reset(void) {
    memset(&g_cadl_ai, 0, sizeof(g_cadl_ai));
}

int32_t cadl_ai_grid_create(int32_t w, int32_t h) {
    if (w <= 0 || h <= 0 || w * h > CADL_AI_MAX_CELLS) return -1;
    for (int32_t i = 0; i < CADL_AI_MAX_GRIDS; i++) {
        if (!g_cadl_ai.grids[i].active) {
            memset(&g_cadl_ai.grids[i], 0, sizeof(cadl_ai_grid_t));
            g_cadl_ai.grids[i].active = 1;
            g_cadl_ai.grids[i].w = w;
            g_cadl_ai.grids[i].h = h;
            return i;
        }
    }
    return -1;
}

void cadl_ai_grid_set_solid(int32_t g, int32_t x, int32_t y, int32_t solid) {
    if (g < 0 || g >= CADL_AI_MAX_GRIDS || !g_cadl_ai.grids[g].active) return;
    cadl_ai_grid_t *gr = &g_cadl_ai.grids[g];
    if (x >= 0 && y >= 0 && x < gr->w && y < gr->h)
        gr->solid[y * gr->w + x] = solid ? 1 : 0;
}

int32_t cadl_ai_astar_find(int32_t g, int32_t sx, int32_t sy, int32_t gx, int32_t gy) {
    g_cadl_ai.path_len = 0;
    if (g < 0 || g >= CADL_AI_MAX_GRIDS || !g_cadl_ai.grids[g].active) return 0;
    cadl_ai_grid_t *gr = &g_cadl_ai.grids[g];
    int32_t w = gr->w, h = gr->h, n = w * h;
    if (sx < 0 || sy < 0 || gx < 0 || gy < 0 || sx >= w || sy >= h || gx >= w || gy >= h) return 0;
    int32_t start = sy * w + sx, goal = gy * w + gx;
    if (gr->solid[start] || gr->solid[goal]) return 0;

    int32_t g_score[CADL_AI_MAX_CELLS];
    int32_t f_score[CADL_AI_MAX_CELLS];
    int32_t came_from[CADL_AI_MAX_CELLS];
    uint8_t state[CADL_AI_MAX_CELLS]; /* 0=unvisited, 1=open, 2=closed */
    for (int32_t i = 0; i < n; i++) { g_score[i] = 1000000; f_score[i] = 1000000; came_from[i] = -1; state[i] = 0; }

    g_score[start] = 0;
    f_score[start] = abs(gx - sx) + abs(gy - sy);
    state[start] = 1;

    static const int32_t dirs[4][2] = {{1,0},{-1,0},{0,1},{0,-1}};
    int32_t found = 0;
    while (1) {
        int32_t cur = -1, best_f = 1000000;
        for (int32_t i = 0; i < n; i++) {
            if (state[i] == 1 && f_score[i] < best_f) { best_f = f_score[i]; cur = i; }
        }
        if (cur < 0) break;
        if (cur == goal) { found = 1; break; }
        state[cur] = 2;
        int32_t cx = cur % w, cy = cur / w;
        for (int d = 0; d < 4; d++) {
            int32_t nx = cx + dirs[d][0], ny = cy + dirs[d][1];
            if (nx < 0 || ny < 0 || nx >= w || ny >= h) continue;
            int32_t ni = ny * w + nx;
            if (gr->solid[ni] || state[ni] == 2) continue;
            int32_t tent = g_score[cur] + 1;
            if (tent < g_score[ni]) {
                came_from[ni] = cur;
                g_score[ni] = tent;
                f_score[ni] = tent + abs(gx - nx) + abs(gy - ny);
                state[ni] = 1;
            }
        }
    }
    if (!found) return 0;

    int32_t rev_x[CADL_AI_MAX_PATH], rev_y[CADL_AI_MAX_PATH], rlen = 0;
    int32_t cur = goal;
    while (cur >= 0 && rlen < CADL_AI_MAX_PATH) {
        rev_x[rlen] = cur % w;
        rev_y[rlen] = cur / w;
        rlen++;
        if (cur == start) break;
        cur = came_from[cur];
    }
    for (int32_t i = 0; i < rlen; i++) {
        g_cadl_ai.path_x[i] = rev_x[rlen - 1 - i];
        g_cadl_ai.path_y[i] = rev_y[rlen - 1 - i];
    }
    g_cadl_ai.path_len = rlen;
    return rlen;
}

int32_t cadl_ai_path_len(void) { return g_cadl_ai.path_len; }
int32_t cadl_ai_path_x(int32_t i) { return (i >= 0 && i < g_cadl_ai.path_len) ? g_cadl_ai.path_x[i] : 0; }
int32_t cadl_ai_path_y(int32_t i) { return (i >= 0 && i < g_cadl_ai.path_len) ? g_cadl_ai.path_y[i] : 0; }

void cadl_ai_flow_build(int32_t g, int32_t gx, int32_t gy) {
    if (g < 0 || g >= CADL_AI_MAX_GRIDS || !g_cadl_ai.grids[g].active) return;
    cadl_ai_grid_t *gr = &g_cadl_ai.grids[g];
    int32_t w = gr->w, h = gr->h, n = w * h;
    if (gx < 0 || gy < 0 || gx >= w || gy >= h) return;
    for (int32_t i = 0; i < n; i++) { gr->flow_dist[i] = 1000000; gr->flow_dx[i] = 0.0f; gr->flow_dy[i] = 0.0f; }

    int32_t q[CADL_AI_MAX_CELLS];
    int32_t head = 0, tail = 0;
    int32_t goal = gy * w + gx;
    if (gr->solid[goal]) return;
    gr->flow_dist[goal] = 0;
    q[tail++] = goal;

    static const int32_t dirs[4][2] = {{1,0},{-1,0},{0,1},{0,-1}};
    while (head < tail) {
        int32_t cur = q[head++];
        int32_t cx = cur % w, cy = cur / w;
        for (int d = 0; d < 4; d++) {
            int32_t nx = cx + dirs[d][0], ny = cy + dirs[d][1];
            if (nx < 0 || ny < 0 || nx >= w || ny >= h) continue;
            int32_t ni = ny * w + nx;
            if (!gr->solid[ni] && gr->flow_dist[ni] > gr->flow_dist[cur] + 1) {
                gr->flow_dist[ni] = gr->flow_dist[cur] + 1;
                q[tail++] = ni;
            }
        }
    }
    /* Compute gradient direction per cell pointing to lowest-distance neighbor */
    for (int32_t y = 0; y < h; y++) {
        for (int32_t x = 0; x < w; x++) {
            int32_t idx = y * w + x;
            if (gr->solid[idx] || gr->flow_dist[idx] >= 1000000 || gr->flow_dist[idx] == 0) continue;
            int32_t best_d = gr->flow_dist[idx];
            float bx = 0.0f, by = 0.0f;
            for (int d = 0; d < 4; d++) {
                int32_t nx = x + dirs[d][0], ny = y + dirs[d][1];
                if (nx < 0 || ny < 0 || nx >= w || ny >= h) continue;
                int32_t nd = gr->flow_dist[ny * w + nx];
                if (nd < best_d) { best_d = nd; bx = (float)dirs[d][0]; by = (float)dirs[d][1]; }
            }
            gr->flow_dx[idx] = bx;
            gr->flow_dy[idx] = by;
        }
    }
}

float cadl_ai_flow_dir_x(int32_t g, int32_t x, int32_t y) {
    if (g < 0 || g >= CADL_AI_MAX_GRIDS || !g_cadl_ai.grids[g].active) return 0.0f;
    cadl_ai_grid_t *gr = &g_cadl_ai.grids[g];
    if (x < 0 || y < 0 || x >= gr->w || y >= gr->h) return 0.0f;
    return gr->flow_dx[y * gr->w + x];
}
float cadl_ai_flow_dir_y(int32_t g, int32_t x, int32_t y) {
    if (g < 0 || g >= CADL_AI_MAX_GRIDS || !g_cadl_ai.grids[g].active) return 0.0f;
    cadl_ai_grid_t *gr = &g_cadl_ai.grids[g];
    if (x < 0 || y < 0 || x >= gr->w || y >= gr->h) return 0.0f;
    return gr->flow_dy[y * gr->w + x];
}
int32_t cadl_ai_flow_dist(int32_t g, int32_t x, int32_t y) {
    if (g < 0 || g >= CADL_AI_MAX_GRIDS || !g_cadl_ai.grids[g].active) return -1;
    cadl_ai_grid_t *gr = &g_cadl_ai.grids[g];
    if (x < 0 || y < 0 || x >= gr->w || y >= gr->h) return -1;
    return gr->flow_dist[y * gr->w + x];
}

void cadl_ai_steer_seek(float px, float py, float vx, float vy, float tx, float ty, float max_spd, float max_force) {
    float dx = tx - px, dy = ty - py;
    float d = sqrtf(dx*dx + dy*dy);
    if (d < 1e-5f) { g_cadl_ai.steer_x = 0.0f; g_cadl_ai.steer_y = 0.0f; return; }
    float des_x = (dx / d) * max_spd, des_y = (dy / d) * max_spd;
    float fx = des_x - vx, fy = des_y - vy;
    float fl = sqrtf(fx*fx + fy*fy);
    if (fl > max_force && fl > 1e-5f) { fx = (fx / fl) * max_force; fy = (fy / fl) * max_force; }
    g_cadl_ai.steer_x = fx; g_cadl_ai.steer_y = fy;
}

void cadl_ai_steer_arrive(float px, float py, float vx, float vy, float tx, float ty, float max_spd, float slow_r) {
    float dx = tx - px, dy = ty - py;
    float d = sqrtf(dx*dx + dy*dy);
    if (d < 1e-5f) { g_cadl_ai.steer_x = -vx; g_cadl_ai.steer_y = -vy; return; }
    float spd = (slow_r > 1e-4f && d < slow_r) ? (max_spd * (d / slow_r)) : max_spd;
    g_cadl_ai.steer_x = (dx / d) * spd - vx;
    g_cadl_ai.steer_y = (dy / d) * spd - vy;
}

float cadl_ai_steer_fx(void) { return g_cadl_ai.steer_x; }
float cadl_ai_steer_fy(void) { return g_cadl_ai.steer_y; }

/* Behavior Tree */
int32_t cadl_ai_bt_create(void) {
    for (int32_t i = 0; i < CADL_AI_MAX_BTS; i++) {
        if (!g_cadl_ai.bts[i].active) {
            memset(&g_cadl_ai.bts[i], 0, sizeof(cadl_ai_bt_t));
            g_cadl_ai.bts[i].active = 1;
            return i;
        }
    }
    return -1;
}

int32_t cadl_ai_bt_add_node(int32_t bt, int32_t kind, int32_t parent_idx) {
    if (bt < 0 || bt >= CADL_AI_MAX_BTS || !g_cadl_ai.bts[bt].active) return -1;
    cadl_ai_bt_t *t = &g_cadl_ai.bts[bt];
    if (t->count >= CADL_AI_MAX_BTNODES) return -1;
    int32_t idx = t->count++;
    memset(&t->nodes[idx], 0, sizeof(cadl_ai_btnode_t));
    t->nodes[idx].kind = kind;
    if (parent_idx >= 0 && parent_idx < idx && t->nodes[parent_idx].child_count < CADL_AI_MAX_CHILD) {
        t->nodes[parent_idx].children[t->nodes[parent_idx].child_count++] = idx;
    }
    return idx;
}

void cadl_ai_bt_set_leaf(int32_t bt, int32_t node_idx, int32_t status) {
    if (bt < 0 || bt >= CADL_AI_MAX_BTS || !g_cadl_ai.bts[bt].active) return;
    if (node_idx >= 0 && node_idx < g_cadl_ai.bts[bt].count)
        g_cadl_ai.bts[bt].nodes[node_idx].leaf_status = status;
}

static int32_t cadl_ai_bt_eval(cadl_ai_bt_t *t, int32_t idx) {
    cadl_ai_btnode_t *n = &t->nodes[idx];
    if (n->kind == 0) return n->leaf_status;
    if (n->kind == 1) { /* SEQUENCE */
        for (int32_t i = 0; i < n->child_count; i++) {
            int32_t s = cadl_ai_bt_eval(t, n->children[i]);
            if (s != 1) return s;
        }
        return 1;
    }
    if (n->kind == 2) { /* SELECTOR */
        for (int32_t i = 0; i < n->child_count; i++) {
            int32_t s = cadl_ai_bt_eval(t, n->children[i]);
            if (s != 0) return s;
        }
        return 0;
    }
    if (n->kind == 3 && n->child_count > 0) { /* INVERTER */
        int32_t s = cadl_ai_bt_eval(t, n->children[0]);
        if (s == 1) return 0;
        if (s == 0) return 1;
        return 2;
    }
    return 0;
}

int32_t cadl_ai_bt_tick(int32_t bt) {
    if (bt < 0 || bt >= CADL_AI_MAX_BTS || !g_cadl_ai.bts[bt].active || g_cadl_ai.bts[bt].count == 0) return 0;
    return cadl_ai_bt_eval(&g_cadl_ai.bts[bt], 0);
}

/* cadl-achievements C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_AC_MAX_ACHS   64
#define CADL_AC_MAX_STATS  64
#define CADL_AC_MAX_LB     64

typedef struct {
    char    id[48];
    char    title[64];
    char    stat_name[48];
    int32_t threshold;
    int32_t unlocked;
} cadl_ac_ach_t;

typedef struct { char name[48]; int32_t val; } cadl_ac_stat_t;
typedef struct { char board[32]; char player[48]; int32_t score; } cadl_ac_lb_t;

static struct {
    int32_t        ach_count;
    cadl_ac_ach_t  achs[CADL_AC_MAX_ACHS];
    int32_t        stat_count;
    cadl_ac_stat_t stats[CADL_AC_MAX_STATS];
    int32_t        lb_count;
    cadl_ac_lb_t   lb[CADL_AC_MAX_LB];
} g_cadl_ac;

void cadl_ach_reset(void) {
    memset(&g_cadl_ac, 0, sizeof(g_cadl_ac));
}

static int32_t cadl_ac_find_ach(const char *id) {
    if (!id) return -1;
    for (int32_t i = 0; i < g_cadl_ac.ach_count; i++)
        if (strcmp(g_cadl_ac.achs[i].id, id) == 0) return i;
    return -1;
}

static int32_t cadl_ac_find_stat(const char *name) {
    if (!name || !name[0]) return -1;
    for (int32_t i = 0; i < g_cadl_ac.stat_count; i++)
        if (strcmp(g_cadl_ac.stats[i].name, name) == 0) return i;
    return -1;
}

int32_t cadl_ach_get_stat(const char *stat_name) {
    int32_t i = cadl_ac_find_stat(stat_name);
    return i >= 0 ? g_cadl_ac.stats[i].val : 0;
}

static void cadl_ac_evaluate_all(void) {
    for (int32_t i = 0; i < g_cadl_ac.ach_count; i++) {
        cadl_ac_ach_t *a = &g_cadl_ac.achs[i];
        if (!a->unlocked && a->stat_name[0] != '\0' && a->threshold > 0) {
            if (cadl_ach_get_stat(a->stat_name) >= a->threshold) a->unlocked = 1;
        }
    }
}

int32_t cadl_ach_define(const char *id, const char *title, const char *stat_name, int32_t threshold) {
    if (!id) return -1;
    int32_t idx = cadl_ac_find_ach(id);
    if (idx < 0) {
        if (g_cadl_ac.ach_count >= CADL_AC_MAX_ACHS) return -1;
        idx = g_cadl_ac.ach_count++;
        memset(&g_cadl_ac.achs[idx], 0, sizeof(cadl_ac_ach_t));
        strncpy(g_cadl_ac.achs[idx].id, id, 47);
    }
    if (title) { strncpy(g_cadl_ac.achs[idx].title, title, 63); g_cadl_ac.achs[idx].title[63] = '\0'; }
    if (stat_name) { strncpy(g_cadl_ac.achs[idx].stat_name, stat_name, 47); g_cadl_ac.achs[idx].stat_name[47] = '\0'; }
    g_cadl_ac.achs[idx].threshold = threshold;
    cadl_ac_evaluate_all();
    return idx;
}

void cadl_ach_set_stat(const char *stat_name, int32_t val) {
    if (!stat_name || !stat_name[0]) return;
    int32_t i = cadl_ac_find_stat(stat_name);
    if (i < 0) {
        if (g_cadl_ac.stat_count >= CADL_AC_MAX_STATS) return;
        i = g_cadl_ac.stat_count++;
        strncpy(g_cadl_ac.stats[i].name, stat_name, 47);
        g_cadl_ac.stats[i].name[47] = '\0';
    }
    g_cadl_ac.stats[i].val = val;
    cadl_ac_evaluate_all();
}

void cadl_ach_inc_stat(const char *stat_name, int32_t delta) {
    cadl_ach_set_stat(stat_name, cadl_ach_get_stat(stat_name) + delta);
}

int32_t cadl_ach_unlock(const char *id) {
    int32_t i = cadl_ac_find_ach(id);
    if (i < 0) return 0;
    g_cadl_ac.achs[i].unlocked = 1;
    return 1;
}

int32_t cadl_ach_unlocked(const char *id) {
    int32_t i = cadl_ac_find_ach(id);
    return (i >= 0 && g_cadl_ac.achs[i].unlocked) ? 1 : 0;
}

float cadl_ach_progress(const char *id) {
    int32_t i = cadl_ac_find_ach(id);
    if (i < 0) return 0.0f;
    cadl_ac_ach_t *a = &g_cadl_ac.achs[i];
    if (a->unlocked) return 1.0f;
    if (a->threshold <= 0) return 0.0f;
    float p = (float)cadl_ach_get_stat(a->stat_name) / (float)a->threshold;
    if (p < 0.0f) p = 0.0f;
    if (p > 1.0f) p = 1.0f;
    return p;
}

int32_t cadl_ach_unlocked_count(void) {
    int32_t c = 0;
    for (int32_t i = 0; i < g_cadl_ac.ach_count; i++) if (g_cadl_ac.achs[i].unlocked) c++;
    return c;
}

int32_t cadl_lb_submit(const char *board, const char *player, int32_t score) {
    if (!board || !player || g_cadl_ac.lb_count >= CADL_AC_MAX_LB) return 0;
    cadl_ac_lb_t *e = &g_cadl_ac.lb[g_cadl_ac.lb_count++];
    memset(e, 0, sizeof(*e));
    strncpy(e->board, board, 31);
    strncpy(e->player, player, 47);
    e->score = score;
    /* Keep leaderboard sorted descending by score */
    for (int32_t i = g_cadl_ac.lb_count - 1; i > 0; i--) {
        if (g_cadl_ac.lb[i].score > g_cadl_ac.lb[i - 1].score) {
            cadl_ac_lb_t tmp = g_cadl_ac.lb[i];
            g_cadl_ac.lb[i] = g_cadl_ac.lb[i - 1];
            g_cadl_ac.lb[i - 1] = tmp;
        }
    }
    return 1;
}

int32_t cadl_lb_count(const char *board) {
    if (!board) return 0;
    int32_t c = 0;
    for (int32_t i = 0; i < g_cadl_ac.lb_count; i++)
        if (strcmp(g_cadl_ac.lb[i].board, board) == 0) c++;
    return c;
}

const char *cadl_lb_rank_player(const char *board, int32_t rank_idx) {
    if (!board || rank_idx < 0) return "";
    int32_t r = 0;
    for (int32_t i = 0; i < g_cadl_ac.lb_count; i++) {
        if (strcmp(g_cadl_ac.lb[i].board, board) == 0) {
            if (r == rank_idx) return g_cadl_ac.lb[i].player;
            r++;
        }
    }
    return "";
}

int32_t cadl_lb_rank_score(const char *board, int32_t rank_idx) {
    if (!board || rank_idx < 0) return 0;
    int32_t r = 0;
    for (int32_t i = 0; i < g_cadl_ac.lb_count; i++) {
        if (strcmp(g_cadl_ac.lb[i].board, board) == 0) {
            if (r == rank_idx) return g_cadl_ac.lb[i].score;
            r++;
        }
    }
    return 0;
}

int32_t cadl_ach_save_json(const char *path) {
    if (!path) return 0;
    FILE *f = fopen(path, "wb");
    if (!f) return 0;
    fprintf(f, "{\n  \"stats\": {");
    for (int32_t i = 0; i < g_cadl_ac.stat_count; i++) {
        fprintf(f, "%s\n    \"%s\": %d", i > 0 ? "," : "", g_cadl_ac.stats[i].name, (int)g_cadl_ac.stats[i].val);
    }
    fprintf(f, "\n  },\n  \"unlocked\": [");
    int32_t first = 1;
    for (int32_t i = 0; i < g_cadl_ac.ach_count; i++) {
        if (g_cadl_ac.achs[i].unlocked) {
            fprintf(f, "%s\"%s\"", first ? "" : ", ", g_cadl_ac.achs[i].id);
            first = 0;
        }
    }
    fprintf(f, "],\n  \"leaderboard\": [");
    for (int32_t i = 0; i < g_cadl_ac.lb_count; i++) {
        fprintf(f, "%s\n    {\"board\": \"%s\", \"player\": \"%s\", \"score\": %d}",
                i > 0 ? "," : "", g_cadl_ac.lb[i].board, g_cadl_ac.lb[i].player, (int)g_cadl_ac.lb[i].score);
    }
    fprintf(f, "\n  ]\n}\n");
    fclose(f);
    return 1;
}

int32_t cadl_ach_load_json(const char *path) {
    if (!path) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0 || sz > 1048576) { fclose(f); return 0; }
    char *buf = (char *)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return 0; }
    size_t rd = fread(buf, 1, (size_t)sz, f);
    buf[rd] = '\0';
    fclose(f);

    /* Restore stats */
    const char *sp = strstr(buf, "\"stats\"");
    if (sp) {
        const char *lb = strchr(sp, '{');
        const char *rb = lb ? strchr(lb, '}') : NULL;
        if (lb && rb) {
            const char *p = lb + 1;
            while (p < rb) {
                const char *q1 = strchr(p, '"');
                if (!q1 || q1 >= rb) break;
                q1++;
                const char *q2 = strchr(q1, '"');
                if (!q2 || q2 >= rb) break;
                char sname[48];
                size_t nl = (size_t)(q2 - q1); if (nl > 47) nl = 47;
                memcpy(sname, q1, nl); sname[nl] = '\0';
                const char *col = strchr(q2, ':');
                if (!col || col >= rb) break;
                cadl_ach_set_stat(sname, atoi(col + 1));
                p = col + 1;
            }
        }
    }
    /* Restore unlocked IDs */
    const char *up = strstr(buf, "\"unlocked\"");
    if (up) {
        const char *lb = strchr(up, '[');
        const char *rb = lb ? strchr(lb, ']') : NULL;
        if (lb && rb) {
            const char *p = lb + 1;
            while (p < rb) {
                const char *q1 = strchr(p, '"');
                if (!q1 || q1 >= rb) break;
                q1++;
                const char *q2 = strchr(q1, '"');
                if (!q2 || q2 >= rb) break;
                char aid[48];
                size_t nl = (size_t)(q2 - q1); if (nl > 47) nl = 47;
                memcpy(aid, q1, nl); aid[nl] = '\0';
                cadl_ach_unlock(aid);
                p = q2 + 1;
            }
        }
    }
    free(buf);
    return 1;
}

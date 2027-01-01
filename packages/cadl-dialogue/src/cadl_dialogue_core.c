/* cadl-dialogue C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <string.h>

#define CADL_DL_MAX_LOC     256
#define CADL_DL_MAX_FLAGS   128
#define CADL_DL_MAX_NODES   128
#define CADL_DL_MAX_CHOICES 6

typedef struct { char locale[12]; char key[48]; char text[224]; } cadl_dl_loc_t;
typedef struct { char name[48]; int32_t val; } cadl_dl_flag_t;
typedef struct {
    char    label_key[48];
    int32_t next_node;
    char    req_flag[48];
    char    set_flag[48];
} cadl_dl_choice_t;

typedef struct {
    char    speaker[48];
    char    text_key[48];
    int32_t choice_count;
    cadl_dl_choice_t choices[CADL_DL_MAX_CHOICES];
} cadl_dl_node_t;

static struct {
    char           cur_locale[12];
    int32_t        loc_count;
    cadl_dl_loc_t  locs[CADL_DL_MAX_LOC];
    int32_t        flag_count;
    cadl_dl_flag_t flags[CADL_DL_MAX_FLAGS];
    int32_t        node_count;
    cadl_dl_node_t nodes[CADL_DL_MAX_NODES];
    int32_t        cur_node;
    float          type_chars;
    int32_t        type_done;
} g_cadl_dl;

static char g_cadl_dl_vis_buf[256];

void cadl_dlg_reset(void) {
    memset(&g_cadl_dl, 0, sizeof(g_cadl_dl));
    strcpy(g_cadl_dl.cur_locale, "en");
    g_cadl_dl.cur_node = -1;
}

void cadl_dlg_loc_set(const char *locale, const char *key, const char *text) {
    if (!locale || !key || !text) return;
    for (int32_t i = 0; i < g_cadl_dl.loc_count; i++) {
        if (strcmp(g_cadl_dl.locs[i].locale, locale) == 0 && strcmp(g_cadl_dl.locs[i].key, key) == 0) {
            strncpy(g_cadl_dl.locs[i].text, text, 223);
            g_cadl_dl.locs[i].text[223] = '\0';
            return;
        }
    }
    if (g_cadl_dl.loc_count >= CADL_DL_MAX_LOC) return;
    cadl_dl_loc_t *l = &g_cadl_dl.locs[g_cadl_dl.loc_count++];
    strncpy(l->locale, locale, 11); l->locale[11] = '\0';
    strncpy(l->key, key, 47); l->key[47] = '\0';
    strncpy(l->text, text, 223); l->text[223] = '\0';
}

void cadl_dlg_loc_use(const char *locale) {
    if (!locale) return;
    strncpy(g_cadl_dl.cur_locale, locale, 11);
    g_cadl_dl.cur_locale[11] = '\0';
}

const char *cadl_dlg_loc_get(const char *key) {
    if (!key) return "";
    for (int32_t i = 0; i < g_cadl_dl.loc_count; i++) {
        if (strcmp(g_cadl_dl.locs[i].locale, g_cadl_dl.cur_locale) == 0 &&
            strcmp(g_cadl_dl.locs[i].key, key) == 0) {
            return g_cadl_dl.locs[i].text;
        }
    }
    /* Fallback to "en" or raw key */
    for (int32_t i = 0; i < g_cadl_dl.loc_count; i++) {
        if (strcmp(g_cadl_dl.locs[i].locale, "en") == 0 &&
            strcmp(g_cadl_dl.locs[i].key, key) == 0) {
            return g_cadl_dl.locs[i].text;
        }
    }
    return key;
}

void cadl_dlg_set_flag(const char *name, int32_t val) {
    if (!name || !name[0]) return;
    for (int32_t i = 0; i < g_cadl_dl.flag_count; i++) {
        if (strcmp(g_cadl_dl.flags[i].name, name) == 0) { g_cadl_dl.flags[i].val = val; return; }
    }
    if (g_cadl_dl.flag_count >= CADL_DL_MAX_FLAGS) return;
    cadl_dl_flag_t *f = &g_cadl_dl.flags[g_cadl_dl.flag_count++];
    strncpy(f->name, name, 47); f->name[47] = '\0';
    f->val = val;
}

int32_t cadl_dlg_get_flag(const char *name) {
    if (!name || !name[0]) return 0;
    for (int32_t i = 0; i < g_cadl_dl.flag_count; i++) {
        if (strcmp(g_cadl_dl.flags[i].name, name) == 0) return g_cadl_dl.flags[i].val;
    }
    return 0;
}

int32_t cadl_dlg_add_node(const char *speaker, const char *text_key) {
    if (g_cadl_dl.node_count >= CADL_DL_MAX_NODES) return -1;
    int32_t id = g_cadl_dl.node_count++;
    cadl_dl_node_t *n = &g_cadl_dl.nodes[id];
    memset(n, 0, sizeof(*n));
    if (speaker) strncpy(n->speaker, speaker, 47);
    if (text_key) strncpy(n->text_key, text_key, 47);
    return id;
}

int32_t cadl_dlg_add_choice(int32_t from_node, const char *label_key, int32_t next_node,
                            const char *req_flag, const char *set_flag) {
    if (from_node < 0 || from_node >= g_cadl_dl.node_count) return -1;
    cadl_dl_node_t *n = &g_cadl_dl.nodes[from_node];
    if (n->choice_count >= CADL_DL_MAX_CHOICES) return -1;
    int32_t idx = n->choice_count++;
    cadl_dl_choice_t *c = &n->choices[idx];
    memset(c, 0, sizeof(*c));
    if (label_key) strncpy(c->label_key, label_key, 47);
    c->next_node = next_node;
    if (req_flag) strncpy(c->req_flag, req_flag, 47);
    if (set_flag) strncpy(c->set_flag, set_flag, 47);
    return idx;
}

void cadl_dlg_start(int32_t node_id) {
    if (node_id < 0 || node_id >= g_cadl_dl.node_count) { g_cadl_dl.cur_node = -1; return; }
    g_cadl_dl.cur_node = node_id;
    g_cadl_dl.type_chars = 0.0f;
    g_cadl_dl.type_done = 0;
}

int32_t cadl_dlg_current_node(void) { return g_cadl_dl.cur_node; }
const char *cadl_dlg_speaker(void) {
    return (g_cadl_dl.cur_node >= 0 && g_cadl_dl.cur_node < g_cadl_dl.node_count) ? g_cadl_dl.nodes[g_cadl_dl.cur_node].speaker : "";
}
const char *cadl_dlg_full_text(void) {
    if (g_cadl_dl.cur_node < 0 || g_cadl_dl.cur_node >= g_cadl_dl.node_count) return "";
    return cadl_dlg_loc_get(g_cadl_dl.nodes[g_cadl_dl.cur_node].text_key);
}

static int32_t cadl_dl_choice_visible(const cadl_dl_choice_t *c) {
    if (c->req_flag[0] == '\0') return 1;
    return cadl_dlg_get_flag(c->req_flag) != 0 ? 1 : 0;
}

int32_t cadl_dlg_choice_count(void) {
    if (g_cadl_dl.cur_node < 0 || g_cadl_dl.cur_node >= g_cadl_dl.node_count) return 0;
    cadl_dl_node_t *n = &g_cadl_dl.nodes[g_cadl_dl.cur_node];
    int32_t vis = 0;
    for (int32_t i = 0; i < n->choice_count; i++) if (cadl_dl_choice_visible(&n->choices[i])) vis++;
    return vis;
}

const char *cadl_dlg_choice_label(int32_t visible_idx) {
    if (g_cadl_dl.cur_node < 0 || g_cadl_dl.cur_node >= g_cadl_dl.node_count) return "";
    cadl_dl_node_t *n = &g_cadl_dl.nodes[g_cadl_dl.cur_node];
    int32_t vis = 0;
    for (int32_t i = 0; i < n->choice_count; i++) {
        if (cadl_dl_choice_visible(&n->choices[i])) {
            if (vis == visible_idx) return cadl_dlg_loc_get(n->choices[i].label_key);
            vis++;
        }
    }
    return "";
}

int32_t cadl_dlg_choose(int32_t visible_idx) {
    if (g_cadl_dl.cur_node < 0 || g_cadl_dl.cur_node >= g_cadl_dl.node_count) return -1;
    cadl_dl_node_t *n = &g_cadl_dl.nodes[g_cadl_dl.cur_node];
    int32_t vis = 0;
    for (int32_t i = 0; i < n->choice_count; i++) {
        if (cadl_dl_choice_visible(&n->choices[i])) {
            if (vis == visible_idx) {
                if (n->choices[i].set_flag[0] != '\0') cadl_dlg_set_flag(n->choices[i].set_flag, 1);
                cadl_dlg_start(n->choices[i].next_node);
                return g_cadl_dl.cur_node;
            }
            vis++;
        }
    }
    return -1;
}

void cadl_dlg_type_update(float dt, float chars_per_sec) {
    const char *full = cadl_dlg_full_text();
    size_t len = strlen(full);
    if (dt > 0.0f && chars_per_sec > 0.0f) g_cadl_dl.type_chars += dt * chars_per_sec;
    if ((size_t)g_cadl_dl.type_chars >= len) {
        g_cadl_dl.type_chars = (float)len;
        g_cadl_dl.type_done = 1;
    }
}

void cadl_dlg_type_skip(void) {
    g_cadl_dl.type_chars = (float)strlen(cadl_dlg_full_text());
    g_cadl_dl.type_done = 1;
}

int32_t cadl_dlg_type_done(void) { return g_cadl_dl.type_done; }

const char *cadl_dlg_visible_text(void) {
    const char *full = cadl_dlg_full_text();
    size_t len = strlen(full);
    size_t n = (size_t)g_cadl_dl.type_chars;
    if (n > len) n = len;
    if (n > 255) n = 255;
    memcpy(g_cadl_dl_vis_buf, full, n);
    g_cadl_dl_vis_buf[n] = '\0';
    return g_cadl_dl_vis_buf;
}

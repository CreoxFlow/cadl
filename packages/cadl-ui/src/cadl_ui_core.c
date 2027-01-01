/* CADL v16C Official Package: cadl-ui implementation (ISO C99 / MSVC-clean) */
#ifndef CADL_UI_CORE_IMPL_DONE
#define CADL_UI_CORE_IMPL_DONE

#include <stdint.h>
#include <string.h>

#define CADL_UI_MAX_CMDS    4096
#define CADL_UI_MAX_STACK   32
#define CADL_UI_MAX_STATE   64
#define CADL_UI_MAX_TEXT    256

typedef struct {
    int32_t kind; /* 1=RECT, 2=TEXT, 3=CLIP_PUSH, 4=CLIP_POP */
    float x, y, w, h;
    uint32_t color;
    char text[64];
} CadlUiDrawCmd;

typedef struct {
    float x, y, w, h;
    float cur_x, cur_y;
    int32_t dir_row;
    float padding;
    float gap;
} CadlUiBox;

typedef struct {
    char id[64];
    float scroll_y;
    char text[CADL_UI_MAX_TEXT];
    int focused;
} CadlUiWidgetState;

static CadlUiDrawCmd     g_ui_cmds[CADL_UI_MAX_CMDS];
static int32_t           g_ui_cmd_count = 0;
static CadlUiBox         g_ui_stack[CADL_UI_MAX_STACK];
static int32_t           g_ui_sp = 0;
static CadlUiWidgetState g_ui_states[CADL_UI_MAX_STATE];
static int32_t           g_ui_state_count = 0;

static float g_ui_mx = 0.0f, g_ui_my = 0.0f, g_ui_scroll = 0.0f;
static int32_t g_ui_mdown = 0;
static char g_ui_typed[64];
static float g_ui_last_x = 0.0f, g_ui_last_y = 0.0f;

static void cadl_ui_push_cmd(int32_t kind, float x, float y, float w, float h, uint32_t color, const char *txt) {
    if (g_ui_cmd_count >= CADL_UI_MAX_CMDS) return;
    CadlUiDrawCmd *c = &g_ui_cmds[g_ui_cmd_count++];
    c->kind = kind; c->x = x; c->y = y; c->w = w; c->h = h; c->color = color;
    if (txt) {
        strncpy(c->text, txt, 63);
        c->text[63] = '\0';
    } else {
        c->text[0] = '\0';
    }
}

static CadlUiWidgetState *cadl_ui_get_state(const char *id) {
    if (!id) id = "";
    for (int32_t i = 0; i < g_ui_state_count; i++) {
        if (strcmp(g_ui_states[i].id, id) == 0) return &g_ui_states[i];
    }
    if (g_ui_state_count >= CADL_UI_MAX_STATE) return &g_ui_states[0];
    CadlUiWidgetState *st = &g_ui_states[g_ui_state_count++];
    memset(st, 0, sizeof(CadlUiWidgetState));
    strncpy(st->id, id, 63);
    return st;
}

static int cadl_ui_hit(float x, float y, float w, float h) {
    return (g_ui_mx >= x && g_ui_mx <= x + w && g_ui_my >= y && g_ui_my <= y + h);
}

static void cadl_ui_alloc_rect(float w, float h, float *ox, float *oy) {
    if (g_ui_sp <= 0) {
        *ox = 0.0f; *oy = 0.0f;
        g_ui_last_x = 0.0f; g_ui_last_y = 0.0f;
        return;
    }
    CadlUiBox *top = &g_ui_stack[g_ui_sp - 1];
    *ox = top->cur_x;
    *oy = top->cur_y;
    g_ui_last_x = *ox;
    g_ui_last_y = *oy;
    if (top->dir_row) {
        top->cur_x += w + top->gap;
    } else {
        top->cur_y += h + top->gap;
    }
}

void cadl_ui_begin_frame(float screen_w, float screen_h, float mouse_x, float mouse_y,
                         int32_t mouse_down, float scroll_delta, const char *typed_chars) {
    (void)screen_w; (void)screen_h;
    g_ui_cmd_count = 0;
    g_ui_sp = 0;
    g_ui_mx = mouse_x;
    g_ui_my = mouse_y;
    g_ui_mdown = mouse_down;
    g_ui_scroll = scroll_delta;
    if (typed_chars) {
        strncpy(g_ui_typed, typed_chars, 63);
        g_ui_typed[63] = '\0';
    } else {
        g_ui_typed[0] = '\0';
    }
}

void cadl_ui_end_frame(void) {
    g_ui_sp = 0;
}

void cadl_ui_begin_panel(const char *id, float x, float y, float w, float h,
                         int32_t dir_row, float padding, float gap) {
    (void)id;
    float px = x, py = y;
    if (g_ui_sp > 0 && x < 0.0f && y < 0.0f) {
        cadl_ui_alloc_rect(w, h, &px, &py);
    }
    cadl_ui_push_cmd(1, px, py, w, h, 0x1E222AFFu, NULL);
    if (g_ui_sp < CADL_UI_MAX_STACK) {
        CadlUiBox *b = &g_ui_stack[g_ui_sp++];
        b->x = px; b->y = py; b->w = w; b->h = h;
        b->cur_x = px + padding;
        b->cur_y = py + padding;
        b->dir_row = dir_row;
        b->padding = padding;
        b->gap = gap;
    }
}

void cadl_ui_end_panel(void) {
    if (g_ui_sp > 0) g_ui_sp--;
}

void cadl_ui_begin_scroll(const char *id, float w, float h, float content_h) {
    float x = 0.0f, y = 0.0f;
    cadl_ui_alloc_rect(w, h, &x, &y);
    CadlUiWidgetState *st = cadl_ui_get_state(id);
    if (cadl_ui_hit(x, y, w, h) && g_ui_scroll != 0.0f) {
        st->scroll_y -= g_ui_scroll * 24.0f;
        float max_s = (content_h > h) ? (content_h - h) : 0.0f;
        if (st->scroll_y < 0.0f) st->scroll_y = 0.0f;
        if (st->scroll_y > max_s) st->scroll_y = max_s;
    }
    cadl_ui_push_cmd(3, x, y, w, h, 0, id);
    if (g_ui_sp < CADL_UI_MAX_STACK) {
        CadlUiBox *b = &g_ui_stack[g_ui_sp++];
        b->x = x; b->y = y; b->w = w; b->h = h;
        b->cur_x = x + 4.0f;
        b->cur_y = y + 4.0f - st->scroll_y;
        b->dir_row = 0;
        b->padding = 4.0f;
        b->gap = 4.0f;
    }
}

float cadl_ui_get_scroll_offset(const char *id) {
    return cadl_ui_get_state(id)->scroll_y;
}

void cadl_ui_end_scroll(void) {
    if (g_ui_sp > 0) g_ui_sp--;
    cadl_ui_push_cmd(4, 0, 0, 0, 0, 0, NULL);
}

void cadl_ui_label(const char *text, float w, float h) {
    float x = 0.0f, y = 0.0f;
    cadl_ui_alloc_rect(w, h, &x, &y);
    cadl_ui_push_cmd(2, x, y, w, h, 0xEAECEF00u, text);
}

int32_t cadl_ui_button(const char *label, float w, float h) {
    float x = 0.0f, y = 0.0f;
    cadl_ui_alloc_rect(w, h, &x, &y);
    int hot = cadl_ui_hit(x, y, w, h);
    int clicked = (hot && g_ui_mdown);
    cadl_ui_push_cmd(1, x, y, w, h, clicked ? 0x5865F2FFu : (hot ? 0x4752C4FFu : 0x313338FFu), NULL);
    cadl_ui_push_cmd(2, x + 8.0f, y + 6.0f, w - 16.0f, h - 12.0f, 0xFFFFFFFFu, label);
    return clicked ? 1 : 0;
}

float cadl_ui_slider(const char *label, float value, float min_v, float max_v, float w, float h) {
    float x = 0.0f, y = 0.0f;
    cadl_ui_alloc_rect(w, h, &x, &y);
    if (max_v <= min_v) max_v = min_v + 1.0f;
    if (cadl_ui_hit(x, y, w, h) && g_ui_mdown) {
        float t = (g_ui_mx - x) / (w > 1.0f ? w : 1.0f);
        if (t < 0.0f) t = 0.0f;
        if (t > 1.0f) t = 1.0f;
        value = min_v + t * (max_v - min_v);
    }
    float norm = (value - min_v) / (max_v - min_v);
    if (norm < 0.0f) norm = 0.0f;
    if (norm > 1.0f) norm = 1.0f;
    cadl_ui_push_cmd(1, x, y, w, h, 0x2B2D31FFu, NULL);
    cadl_ui_push_cmd(1, x, y, w * norm, h, 0x5865F2FFu, NULL);
    cadl_ui_push_cmd(2, x + 6.0f, y + 4.0f, w, h, 0xFFFFFFFFu, label);
    return value;
}

void cadl_ui_text_set(const char *id, const char *initial) {
    CadlUiWidgetState *st = cadl_ui_get_state(id);
    if (initial) {
        strncpy(st->text, initial, CADL_UI_MAX_TEXT - 1);
        st->text[CADL_UI_MAX_TEXT - 1] = '\0';
    }
}

int32_t cadl_ui_text_input(const char *id, float w, float h) {
    float x = 0.0f, y = 0.0f;
    cadl_ui_alloc_rect(w, h, &x, &y);
    CadlUiWidgetState *st = cadl_ui_get_state(id);
    if (g_ui_mdown) {
        st->focused = cadl_ui_hit(x, y, w, h);
    }
    int changed = 0;
    if (st->focused && g_ui_typed[0] != '\0') {
        size_t cur_len = strlen(st->text);
        size_t add_len = strlen(g_ui_typed);
        if (cur_len + add_len < CADL_UI_MAX_TEXT - 1) {
            strcat(st->text, g_ui_typed);
            changed = 1;
        }
    }
    cadl_ui_push_cmd(1, x, y, w, h, st->focused ? 0x383A40FFu : 0x1E1F22FFu, NULL);
    cadl_ui_push_cmd(2, x + 8.0f, y + 6.0f, w - 16.0f, h - 12.0f, 0xFFFFFFFFu, st->text);
    return changed;
}

const char *cadl_ui_text_value(const char *id) {
    return cadl_ui_get_state(id)->text;
}

int32_t cadl_ui_draw_cmd_count(void) { return g_ui_cmd_count; }
int32_t cadl_ui_draw_cmd_kind(int32_t idx) { return (idx >= 0 && idx < g_ui_cmd_count) ? g_ui_cmds[idx].kind : 0; }
float   cadl_ui_draw_cmd_x(int32_t idx)    { return (idx >= 0 && idx < g_ui_cmd_count) ? g_ui_cmds[idx].x : 0.0f; }
float   cadl_ui_draw_cmd_y(int32_t idx)    { return (idx >= 0 && idx < g_ui_cmd_count) ? g_ui_cmds[idx].y : 0.0f; }
float   cadl_ui_draw_cmd_w(int32_t idx)    { return (idx >= 0 && idx < g_ui_cmd_count) ? g_ui_cmds[idx].w : 0.0f; }
float   cadl_ui_draw_cmd_h(int32_t idx)    { return (idx >= 0 && idx < g_ui_cmd_count) ? g_ui_cmds[idx].h : 0.0f; }
float   cadl_ui_last_widget_x(void)        { return g_ui_last_x; }
float   cadl_ui_last_widget_y(void)        { return g_ui_last_y; }

#endif /* CADL_UI_CORE_IMPL_DONE */

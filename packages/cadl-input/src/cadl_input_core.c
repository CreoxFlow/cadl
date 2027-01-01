/* cadl-input C99 implementation (GCC/Clang/MSVC portable) */
#include <math.h>
#include <stdint.h>
#include <string.h>

#define CADL_IN_MAX_KEYS      512
#define CADL_IN_MAX_MBTNS     16
#define CADL_IN_MAX_PADS      4
#define CADL_IN_MAX_PBTNS     32
#define CADL_IN_MAX_PAXES     8
#define CADL_IN_MAX_ACTIONS   64
#define CADL_IN_MAX_BINDINGS  8
#define CADL_IN_MAX_COYOTE    16

typedef struct {
    int32_t kind; /* 0=KEY, 1=MOUSE_BTN, 2=PAD_BTN, 3=PAD_AXIS */
    int32_t pad;
    int32_t code;
    float   deadzone;
    float   scale;
} cadl_in_binding_t;

typedef struct {
    char name[48];
    int32_t active;
    int32_t bind_count;
    cadl_in_binding_t binds[CADL_IN_MAX_BINDINGS];
    float   value;
    int32_t down;
    int32_t prev_down;
    float   buffer_window;
    float   buffer_timer;
} cadl_in_action_t;

static struct {
    int32_t keys[CADL_IN_MAX_KEYS];
    int32_t mbtns[CADL_IN_MAX_MBTNS];
    int32_t pbtns[CADL_IN_MAX_PADS][CADL_IN_MAX_PBTNS];
    float   paxes[CADL_IN_MAX_PADS][CADL_IN_MAX_PAXES];
    float   mx, my, prev_mx, prev_my;
    int32_t mouse_init;
    int32_t action_count;
    cadl_in_action_t actions[CADL_IN_MAX_ACTIONS];
    float   coyote_timer[CADL_IN_MAX_COYOTE];
} g_cadl_in;

static int32_t cadl_in_find_or_create(const char *name) {
    if (!name) return -1;
    for (int32_t i = 0; i < g_cadl_in.action_count; i++) {
        if (strcmp(g_cadl_in.actions[i].name, name) == 0) return i;
    }
    if (g_cadl_in.action_count >= CADL_IN_MAX_ACTIONS) return -1;
    int32_t idx = g_cadl_in.action_count++;
    memset(&g_cadl_in.actions[idx], 0, sizeof(cadl_in_action_t));
    strncpy(g_cadl_in.actions[idx].name, name, sizeof(g_cadl_in.actions[idx].name) - 1);
    g_cadl_in.actions[idx].active = 1;
    return idx;
}

static int32_t cadl_in_find(const char *name) {
    if (!name) return -1;
    for (int32_t i = 0; i < g_cadl_in.action_count; i++) {
        if (strcmp(g_cadl_in.actions[i].name, name) == 0) return i;
    }
    return -1;
}

void cadl_input_reset(void) {
    memset(&g_cadl_in, 0, sizeof(g_cadl_in));
}

void cadl_input_set_key(int32_t key_code, int32_t down) {
    if (key_code >= 0 && key_code < CADL_IN_MAX_KEYS) g_cadl_in.keys[key_code] = down ? 1 : 0;
}

void cadl_input_set_mouse_btn(int32_t btn, int32_t down) {
    if (btn >= 0 && btn < CADL_IN_MAX_MBTNS) g_cadl_in.mbtns[btn] = down ? 1 : 0;
}

void cadl_input_set_mouse_pos(float x, float y) {
    if (!g_cadl_in.mouse_init) {
        g_cadl_in.prev_mx = x;
        g_cadl_in.prev_my = y;
        g_cadl_in.mouse_init = 1;
    }
    g_cadl_in.mx = x;
    g_cadl_in.my = y;
}

void cadl_input_set_gamepad_btn(int32_t pad, int32_t btn, int32_t down) {
    if (pad >= 0 && pad < CADL_IN_MAX_PADS && btn >= 0 && btn < CADL_IN_MAX_PBTNS)
        g_cadl_in.pbtns[pad][btn] = down ? 1 : 0;
}

void cadl_input_set_gamepad_axis(int32_t pad, int32_t axis, float raw_val) {
    if (pad >= 0 && pad < CADL_IN_MAX_PADS && axis >= 0 && axis < CADL_IN_MAX_PAXES)
        g_cadl_in.paxes[pad][axis] = raw_val;
}

int32_t cadl_input_define_action(const char *name) {
    return cadl_in_find_or_create(name);
}

static void cadl_in_add_bind(const char *action, int32_t kind, int32_t pad, int32_t code, float dz, float scale) {
    int32_t idx = cadl_in_find_or_create(action);
    if (idx < 0) return;
    cadl_in_action_t *a = &g_cadl_in.actions[idx];
    if (a->bind_count >= CADL_IN_MAX_BINDINGS) return;
    cadl_in_binding_t *b = &a->binds[a->bind_count++];
    b->kind = kind;
    b->pad = pad;
    b->code = code;
    b->deadzone = dz;
    b->scale = scale;
}

void cadl_input_bind_key(const char *action, int32_t key_code, float scale) {
    cadl_in_add_bind(action, 0, 0, key_code, 0.0f, scale);
}

void cadl_input_bind_mouse(const char *action, int32_t btn, float scale) {
    cadl_in_add_bind(action, 1, 0, btn, 0.0f, scale);
}

void cadl_input_bind_gamepad_btn(const char *action, int32_t pad, int32_t btn, float scale) {
    cadl_in_add_bind(action, 2, pad, btn, 0.0f, scale);
}

void cadl_input_bind_gamepad_axis(const char *action, int32_t pad, int32_t axis, float deadzone, float scale) {
    cadl_in_add_bind(action, 3, pad, axis, deadzone, scale);
}

void cadl_input_set_buffer_window(const char *action, float seconds) {
    int32_t idx = cadl_in_find_or_create(action);
    if (idx >= 0) g_cadl_in.actions[idx].buffer_window = seconds > 0.0f ? seconds : 0.0f;
}

void cadl_input_begin_frame(float dt) {
    if (dt < 0.0f) dt = 0.0f;
    for (int32_t i = 0; i < g_cadl_in.action_count; i++) {
        cadl_in_action_t *a = &g_cadl_in.actions[i];
        a->prev_down = a->down;
        float best = 0.0f;
        for (int32_t j = 0; j < a->bind_count; j++) {
            cadl_in_binding_t *b = &a->binds[j];
            float v = 0.0f;
            if (b->kind == 0 && b->code >= 0 && b->code < CADL_IN_MAX_KEYS) {
                v = g_cadl_in.keys[b->code] ? b->scale : 0.0f;
            } else if (b->kind == 1 && b->code >= 0 && b->code < CADL_IN_MAX_MBTNS) {
                v = g_cadl_in.mbtns[b->code] ? b->scale : 0.0f;
            } else if (b->kind == 2 && b->pad >= 0 && b->pad < CADL_IN_MAX_PADS && b->code >= 0 && b->code < CADL_IN_MAX_PBTNS) {
                v = g_cadl_in.pbtns[b->pad][b->code] ? b->scale : 0.0f;
            } else if (b->kind == 3 && b->pad >= 0 && b->pad < CADL_IN_MAX_PADS && b->code >= 0 && b->code < CADL_IN_MAX_PAXES) {
                float raw = g_cadl_in.paxes[b->pad][b->code];
                float abs_r = raw < 0.0f ? -raw : raw;
                if (abs_r > b->deadzone) {
                    float norm = (abs_r - b->deadzone) / (1.0f - b->deadzone);
                    if (norm > 1.0f) norm = 1.0f;
                    v = (raw < 0.0f ? -norm : norm) * b->scale;
                }
            }
            if (fabsf(v) > fabsf(best)) best = v;
        }
        a->value = best;
        a->down = fabsf(best) >= 0.5f ? 1 : 0;

        if (a->buffer_timer > 0.0f) {
            a->buffer_timer -= dt;
            if (a->buffer_timer < 0.0f) a->buffer_timer = 0.0f;
        }
        if (a->down && !a->prev_down && a->buffer_window > 0.0f) {
            a->buffer_timer = a->buffer_window;
        }
    }
    /* Note: mouse delta is computed against previous frame pos, then prev is updated on next move */
}

int32_t cadl_input_down(const char *action) {
    int32_t idx = cadl_in_find(action);
    return idx >= 0 ? g_cadl_in.actions[idx].down : 0;
}

int32_t cadl_input_pressed(const char *action) {
    int32_t idx = cadl_in_find(action);
    if (idx < 0) return 0;
    return (g_cadl_in.actions[idx].down && !g_cadl_in.actions[idx].prev_down) ? 1 : 0;
}

int32_t cadl_input_released(const char *action) {
    int32_t idx = cadl_in_find(action);
    if (idx < 0) return 0;
    return (!g_cadl_in.actions[idx].down && g_cadl_in.actions[idx].prev_down) ? 1 : 0;
}

float cadl_input_value(const char *action) {
    int32_t idx = cadl_in_find(action);
    return idx >= 0 ? g_cadl_in.actions[idx].value : 0.0f;
}

int32_t cadl_input_buffered(const char *action) {
    int32_t idx = cadl_in_find(action);
    return (idx >= 0 && g_cadl_in.actions[idx].buffer_timer > 0.0f) ? 1 : 0;
}

int32_t cadl_input_consume_buffer(const char *action) {
    int32_t idx = cadl_in_find(action);
    if (idx >= 0 && g_cadl_in.actions[idx].buffer_timer > 0.0f) {
        g_cadl_in.actions[idx].buffer_timer = 0.0f;
        return 1;
    }
    return 0;
}

static void cadl_in_axis2d_calc(const char *ax_x, const char *ax_y, float rdz, float *ox, float *oy) {
    float x = cadl_input_value(ax_x);
    float y = cadl_input_value(ax_y);
    float len = sqrtf(x * x + y * y);
    if (len <= rdz || len < 1e-6f) {
        *ox = 0.0f; *oy = 0.0f;
        return;
    }
    float scaled = (len - rdz) / (1.0f - rdz);
    if (scaled > 1.0f) scaled = 1.0f;
    *ox = (x / len) * scaled;
    *oy = (y / len) * scaled;
}

float cadl_input_axis2d_x(const char *ax_x, const char *ax_y, float radial_deadzone) {
    float x, y;
    cadl_in_axis2d_calc(ax_x, ax_y, radial_deadzone, &x, &y);
    return x;
}

float cadl_input_axis2d_y(const char *ax_x, const char *ax_y, float radial_deadzone) {
    float x, y;
    cadl_in_axis2d_calc(ax_x, ax_y, radial_deadzone, &x, &y);
    return y;
}

float cadl_input_mouse_x(void) { return g_cadl_in.mx; }
float cadl_input_mouse_y(void) { return g_cadl_in.my; }
float cadl_input_mouse_dx(void) {
    float d = g_cadl_in.mx - g_cadl_in.prev_mx;
    g_cadl_in.prev_mx = g_cadl_in.mx;
    return d;
}
float cadl_input_mouse_dy(void) {
    float d = g_cadl_in.my - g_cadl_in.prev_my;
    g_cadl_in.prev_my = g_cadl_in.my;
    return d;
}

void cadl_input_coyote_update(int32_t id, int32_t grounded, float dt, float grace_sec) {
    if (id < 0 || id >= CADL_IN_MAX_COYOTE) return;
    if (grounded) {
        g_cadl_in.coyote_timer[id] = grace_sec;
    } else {
        g_cadl_in.coyote_timer[id] -= dt;
        if (g_cadl_in.coyote_timer[id] < 0.0f) g_cadl_in.coyote_timer[id] = 0.0f;
    }
}

int32_t cadl_input_coyote_valid(int32_t id) {
    if (id < 0 || id >= CADL_IN_MAX_COYOTE) return 0;
    return g_cadl_in.coyote_timer[id] > 0.0f ? 1 : 0;
}

int32_t cadl_input_coyote_consume(int32_t id) {
    if (id < 0 || id >= CADL_IN_MAX_COYOTE) return 0;
    if (g_cadl_in.coyote_timer[id] > 0.0f) {
        g_cadl_in.coyote_timer[id] = 0.0f;
        return 1;
    }
    return 0;
}

/* CADL Official Package: cadl-input
 * Action-mapped input (keyboard, mouse, gamepad) with deadzones,
 * input buffering, and coyote-time helpers.
 */
#ifndef CADL_INPUT_H
#define CADL_INPUT_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Device constants: 0=KEY, 1=MOUSE_BTN, 2=GAMEPAD_BTN, 3=GAMEPAD_AXIS */
void    cadl_input_reset(void);
void    cadl_input_begin_frame(float dt);

/* Raw hardware state injectors (called by window/platform layer or tests) */
void    cadl_input_set_key(int32_t key_code, int32_t down);
void    cadl_input_set_mouse_btn(int32_t btn, int32_t down);
void    cadl_input_set_mouse_pos(float x, float y);
void    cadl_input_set_gamepad_btn(int32_t pad, int32_t btn, int32_t down);
void    cadl_input_set_gamepad_axis(int32_t pad, int32_t axis, float raw_val);

/* Action registration & bindings */
int32_t cadl_input_define_action(const char *name);
void    cadl_input_bind_key(const char *action, int32_t key_code, float scale);
void    cadl_input_bind_mouse(const char *action, int32_t btn, float scale);
void    cadl_input_bind_gamepad_btn(const char *action, int32_t pad, int32_t btn, float scale);
void    cadl_input_bind_gamepad_axis(const char *action, int32_t pad, int32_t axis, float deadzone, float scale);
void    cadl_input_set_buffer_window(const char *action, float seconds);

/* Action queries */
int32_t cadl_input_down(const char *action);
int32_t cadl_input_pressed(const char *action);
int32_t cadl_input_released(const char *action);
float   cadl_input_value(const char *action);
int32_t cadl_input_buffered(const char *action);
int32_t cadl_input_consume_buffer(const char *action);

/* Normalized 2D stick / movement helper */
float   cadl_input_axis2d_x(const char *ax_x, const char *ax_y, float radial_deadzone);
float   cadl_input_axis2d_y(const char *ax_x, const char *ax_y, float radial_deadzone);

/* Mouse queries */
float   cadl_input_mouse_x(void);
float   cadl_input_mouse_y(void);
float   cadl_input_mouse_dx(void);
float   cadl_input_mouse_dy(void);

/* Coyote-time helper (up to 16 independent timers, e.g. per-player) */
void    cadl_input_coyote_update(int32_t id, int32_t grounded, float dt, float grace_sec);
int32_t cadl_input_coyote_valid(int32_t id);
int32_t cadl_input_coyote_consume(int32_t id);

#ifdef __cplusplus
}
#endif

#ifndef CADL_INPUT_NO_IMPL
#include "../src/cadl_input_core.c"
#endif

#endif /* CADL_INPUT_H */

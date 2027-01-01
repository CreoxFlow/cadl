/* CADL v16C Official Package: cadl-ui
 * Immediate-mode GPU flexbox layout engine (panels, buttons, text inputs,
 * scroll lists, inspector sliders) emitting a flat GPU draw-command list.
 */
#ifndef CADL_UI_H
#define CADL_UI_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Layout direction constants: 0 = COLUMN (vertical), 1 = ROW (horizontal) */
void    cadl_ui_begin_frame(float screen_w, float screen_h, float mouse_x, float mouse_y,
                            int32_t mouse_down, float scroll_delta, const char *typed_chars);
void    cadl_ui_end_frame(void);

/* Flexbox Panels & Scroll Containers */
void    cadl_ui_begin_panel(const char *id, float x, float y, float w, float h,
                            int32_t dir_row, float padding, float gap);
void    cadl_ui_end_panel(void);
void    cadl_ui_begin_scroll(const char *id, float w, float h, float content_h);
float   cadl_ui_get_scroll_offset(const char *id);
void    cadl_ui_end_scroll(void);

/* Interactive Widgets */
void    cadl_ui_label(const char *text, float w, float h);
int32_t cadl_ui_button(const char *label, float w, float h);
float   cadl_ui_slider(const char *label, float value, float min_v, float max_v, float w, float h);
int32_t cadl_ui_text_input(const char *id, float w, float h);
const char *cadl_ui_text_value(const char *id);
void    cadl_ui_text_set(const char *id, const char *initial);

/* GPU Draw-Command Buffer Inspection */
int32_t cadl_ui_draw_cmd_count(void);
int32_t cadl_ui_draw_cmd_kind(int32_t idx); /* 1=RECT, 2=TEXT, 3=CLIP_PUSH, 4=CLIP_POP */
float   cadl_ui_draw_cmd_x(int32_t idx);
float   cadl_ui_draw_cmd_y(int32_t idx);
float   cadl_ui_draw_cmd_w(int32_t idx);
float   cadl_ui_draw_cmd_h(int32_t idx);
float   cadl_ui_last_widget_x(void);
float   cadl_ui_last_widget_y(void);

#ifdef __cplusplus
}
#endif

#ifndef CADL_UI_NO_IMPL
#include "../src/cadl_ui_core.c"
#endif

#endif /* CADL_UI_H */

/* CADL Official Package: cadl-debug
 * Toggleable F3 debug overlay: 3D wireframe gizmos (lines, boxes, spheres, rays),
 * live variable sliders/toggles, rolling FPS/frame-time stats, and dev console.
 */
#ifndef CADL_DEBUG_H
#define CADL_DEBUG_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void        cadl_dbg_reset(void);
void        cadl_dbg_set_visible(int32_t visible);
void        cadl_dbg_toggle_visible(void);
int32_t     cadl_dbg_visible(void);
void        cadl_dbg_begin_frame(float frame_ms);

/* 3D Wireframe Gizmos: 1=LINE, 2=BOX, 3=SPHERE, 4=RAY */
void        cadl_dbg_draw_line(float ax, float ay, float az, float bx, float by, float bz, uint32_t rgba);
void        cadl_dbg_draw_box(float cx, float cy, float cz, float hx, float hy, float hz, uint32_t rgba);
void        cadl_dbg_draw_sphere(float cx, float cy, float cz, float radius, uint32_t rgba);
void        cadl_dbg_draw_ray(float ox, float oy, float oz, float dx, float dy, float dz, float len, uint32_t rgba);
int32_t     cadl_dbg_gizmo_count(void);
int32_t     cadl_dbg_gizmo_kind(int32_t idx);

/* Live Variable Sliders & Toggles */
float       cadl_dbg_slider(const char *name, float default_val, float min_v, float max_v);
void        cadl_dbg_set_var(const char *name, float val);
float       cadl_dbg_get_var(const char *name, float default_val);
int32_t     cadl_dbg_var_count(void);

/* Rolling FPS / Frame-Time Graph */
float       cadl_dbg_avg_ms(void);
float       cadl_dbg_p99_ms(void);
float       cadl_dbg_fps(void);

/* In-Game Dev Console */
void        cadl_dbg_console_log(const char *msg);
int32_t     cadl_dbg_console_exec(const char *cmd_line);
int32_t     cadl_dbg_console_log_count(void);
const char *cadl_dbg_console_last_log(void);

#ifdef __cplusplus
}
#endif

#ifndef CADL_DEBUG_NO_IMPL
#include "../src/cadl_debug_core.c"
#endif

#endif /* CADL_DEBUG_H */

/* CADL Official Package: cadl-scene
 * Scene & state stack, fade transitions, fixed-timestep accumulator,
 * and @persist-safe hot-reload state serialization.
 */
#ifndef CADL_SCENE_H
#define CADL_SCENE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void        cadl_scene_reset(void);
int32_t     cadl_scene_register(const char *name);
int32_t     cadl_scene_find(const char *name);
const char *cadl_scene_name(int32_t id);

/* Stack operations */
int32_t     cadl_scene_push(int32_t id);
int32_t     cadl_scene_pop(void);
int32_t     cadl_scene_replace(int32_t id);
int32_t     cadl_scene_current(void);
int32_t     cadl_scene_depth(void);
int32_t     cadl_scene_at(int32_t stack_idx);
int32_t     cadl_scene_just_entered(void);
int32_t     cadl_scene_just_exited(void);
int32_t     cadl_scene_is_paused_underneath(int32_t id);

/* Smooth fade transitions */
void        cadl_scene_transition_to(int32_t target_id, float duration_sec);
void        cadl_scene_update(float frame_dt);
float       cadl_scene_fade_alpha(void);
int32_t     cadl_scene_is_transitioning(void);

/* Fixed-timestep accumulator loop hook */
int32_t     cadl_scene_step_begin(float frame_dt, float fixed_dt, int32_t max_steps);
float       cadl_scene_interp_alpha(void);
int32_t     cadl_scene_tick_count(void);

/* @persist-safe hot-reload boundary */
const char *cadl_scene_export_state(void);
int32_t     cadl_scene_import_state(const char *blob);

#ifdef __cplusplus
}
#endif

#ifndef CADL_SCENE_NO_IMPL
#include "../src/cadl_scene_core.c"
#endif

#endif /* CADL_SCENE_H */

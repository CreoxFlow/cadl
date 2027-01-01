/* CADL Official Package: cadl-tween
 * Easing curves, chained timelines, spring dampers, hitstop & cooldown timers.
 */
#ifndef CADL_TWEEN_H
#define CADL_TWEEN_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Easing kinds:
 * 0=LINEAR, 1=IN_QUAD, 2=OUT_QUAD, 3=IN_OUT_CUBIC,
 * 4=OUT_BACK, 5=OUT_ELASTIC, 6=OUT_BOUNCE
 */
void    cadl_tween_reset(void);
float   cadl_ease(int32_t kind, float t);

/* Chained Timelines (up to 32 timelines, 16 segments each) */
int32_t cadl_timeline_create(int32_t loop);
void    cadl_timeline_add(int32_t tl, float from_v, float to_v, float duration, int32_t ease_kind);
void    cadl_timeline_update(int32_t tl, float dt);
float   cadl_timeline_value(int32_t tl);
int32_t cadl_timeline_done(int32_t tl);
void    cadl_timeline_restart(int32_t tl);

/* Spring Dampers (up to 32 springs) */
int32_t cadl_spring_create(float initial, float stiffness, float damping);
void    cadl_spring_set_target(int32_t sp, float target);
void    cadl_spring_impulse(int32_t sp, float vel_delta);
float   cadl_spring_update(int32_t sp, float dt);
float   cadl_spring_value(int32_t sp);

/* Hitstop & Named Cooldown Timers */
void    cadl_hitstop_trigger(float duration_sec);
float   cadl_hitstop_filter_dt(float raw_dt);
int32_t cadl_hitstop_active(void);

void    cadl_cooldown_start(const char *name, float duration_sec);
void    cadl_cooldown_update_all(float dt);
int32_t cadl_cooldown_ready(const char *name);
float   cadl_cooldown_remaining(const char *name);

#ifdef __cplusplus
}
#endif

#ifndef CADL_TWEEN_NO_IMPL
#include "../src/cadl_tween_core.c"
#endif

#endif /* CADL_TWEEN_H */

/* CADL Official Package: cadl-particles
 * SoA-layout particle pool with burst/continuous emitters, gravity/drag/attractors,
 * color/size-over-lifetime curves, and hot-reloadable emitter config.
 */
#ifndef CADL_PARTICLES_H
#define CADL_PARTICLES_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void    cadl_pt_reset(void);
int32_t cadl_pt_create_emitter(float x, float y, float z, float rate_per_sec, float life_sec);
void    cadl_pt_set_pos(int32_t em, float x, float y, float z);
void    cadl_pt_set_velocity(int32_t em, float vx, float vy, float vz, float spread);
void    cadl_pt_set_forces(int32_t em, float gravity_y, float drag);
void    cadl_pt_set_size_curve(int32_t em, float start_size, float end_size);
void    cadl_pt_set_color_curve(int32_t em, float r0, float g0, float b0, float a0,
                                float r1, float g1, float b1, float a1);
void    cadl_pt_set_attractor(int32_t em, float ax, float ay, float az, float strength);
void    cadl_pt_burst(int32_t em, int32_t count);
void    cadl_pt_step(float dt);

/* SoA particle inspection for GPU instancing / rendering */
int32_t cadl_pt_alive_count(void);
float   cadl_pt_x(int32_t idx);
float   cadl_pt_y(int32_t idx);
float   cadl_pt_z(int32_t idx);
float   cadl_pt_size(int32_t idx);
float   cadl_pt_alpha(int32_t idx);
float   cadl_pt_r(int32_t idx);
float   cadl_pt_g(int32_t idx);
float   cadl_pt_b(int32_t idx);

#ifdef __cplusplus
}
#endif

#ifndef CADL_PARTICLES_NO_IMPL
#include "../src/cadl_particles_core.c"
#endif

#endif /* CADL_PARTICLES_H */

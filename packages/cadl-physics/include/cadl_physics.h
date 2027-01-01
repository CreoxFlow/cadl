/* CADL v16C Official Package: cadl-physics (2D Box2D v3 + 3D JoltC-compatible)
 * Pure ISO C99 handle-based rigid body, collision, raycast, and trigger sensor engine.
 * Compile with -DCADL_USE_BOX2D or -DCADL_USE_JOLTC to delegate to external vendored libraries.
 */
#ifndef CADL_PHYSICS_H
#define CADL_PHYSICS_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/* --- 2D Physics (Box2D v3 handle API) --- */
int32_t cadl_phys2d_world_create(float gx, float gy);
void    cadl_phys2d_world_destroy(int32_t world_id);
int32_t cadl_phys2d_body_create(int32_t world_id, int32_t is_dynamic, int32_t is_sensor,
                                float x, float y, float half_w, float half_h, float restitution);
void    cadl_phys2d_body_set_vel(int32_t world_id, int32_t body_id, float vx, float vy);
void    cadl_phys2d_body_apply_impulse(int32_t world_id, int32_t body_id, float ix, float iy);
float   cadl_phys2d_body_x(int32_t world_id, int32_t body_id);
float   cadl_phys2d_body_y(int32_t world_id, int32_t body_id);
float   cadl_phys2d_body_vy(int32_t world_id, int32_t body_id);
int32_t cadl_phys2d_world_step(int32_t world_id, float dt, int32_t substeps);
int32_t cadl_phys2d_sensor_overlaps(int32_t world_id, int32_t sensor_body_id);
int32_t cadl_phys2d_raycast(int32_t world_id, float ox, float oy, float dx, float dy, float max_dist);
float   cadl_phys2d_raycast_hit_dist(int32_t world_id);

/* --- 3D Physics (cadl-physics3d / JoltC-compatible interface) --- */
int32_t cadl_phys3d_world_create(float gx, float gy, float gz);
void    cadl_phys3d_world_destroy(int32_t world_id);
int32_t cadl_phys3d_body_create_box(int32_t world_id, int32_t is_dynamic,
                                    float x, float y, float z, float hx, float hy, float hz, float restitution);
float   cadl_phys3d_body_x(int32_t world_id, int32_t body_id);
float   cadl_phys3d_body_y(int32_t world_id, int32_t body_id);
float   cadl_phys3d_body_z(int32_t world_id, int32_t body_id);
void    cadl_phys3d_world_step(int32_t world_id, float dt, int32_t substeps);
int32_t cadl_phys3d_raycast(int32_t world_id, float ox, float oy, float oz,
                            float dx, float dy, float dz, float max_dist);
float   cadl_phys3d_raycast_hit_dist(int32_t world_id);

#ifdef __cplusplus
}
#endif

#ifndef CADL_PHYSICS_NO_IMPL
#include "../src/cadl_physics_core.c"
#endif

#endif /* CADL_PHYSICS_H */

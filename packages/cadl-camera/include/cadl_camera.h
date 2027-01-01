/* CADL Official Package: cadl-camera
 * 2D follow + 3D FPS/orbit/top-down cameras, smooth damping, trauma shake,
 * 6-plane frustum culling, and screen-to-world raycasting.
 */
#ifndef CADL_CAMERA_H
#define CADL_CAMERA_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Camera modes: 0=2D_FOLLOW, 1=3D_FPS, 2=3D_ORBIT, 3=3D_TOPDOWN */
void    cadl_cam_reset(void);
int32_t cadl_cam_create(int32_t mode, float fov_deg, float aspect, float near_z, float far_z);
void    cadl_cam_set_pos(int32_t id, float x, float y, float z);
void    cadl_cam_set_target(int32_t id, float x, float y, float z);
void    cadl_cam_set_angles(int32_t id, float yaw_rad, float pitch_rad);
void    cadl_cam_look_delta(int32_t id, float dyaw, float dpitch);
void    cadl_cam_set_orbit(int32_t id, float distance, float yaw_rad, float pitch_rad);
void    cadl_cam_set_damping(int32_t id, float smoothing);
void    cadl_cam_set_zoom(int32_t id, float zoom);
void    cadl_cam_add_trauma(int32_t id, float trauma);
void    cadl_cam_set_shake_params(int32_t id, float max_offset, float decay_rate);
void    cadl_cam_update(int32_t id, float dt);

/* State & basis getters */
float   cadl_cam_pos_x(int32_t id);
float   cadl_cam_pos_y(int32_t id);
float   cadl_cam_pos_z(int32_t id);
float   cadl_cam_fwd_x(int32_t id);
float   cadl_cam_fwd_y(int32_t id);
float   cadl_cam_fwd_z(int32_t id);
float   cadl_cam_shake_offset_x(int32_t id);
float   cadl_cam_shake_offset_y(int32_t id);
float   cadl_cam_trauma(int32_t id);

/* Frustum culling & screen-to-world raycast */
int32_t cadl_cam_sphere_in_frustum(int32_t id, float cx, float cy, float cz, float radius);
int32_t cadl_cam_aabb_in_frustum(int32_t id, float min_x, float min_y, float min_z, float max_x, float max_y, float max_z);
void    cadl_cam_screen_ray(int32_t id, float sx, float sy, float vw, float vh);
float   cadl_cam_ray_ox(void);
float   cadl_cam_ray_oy(void);
float   cadl_cam_ray_oz(void);
float   cadl_cam_ray_dx(void);
float   cadl_cam_ray_dy(void);
float   cadl_cam_ray_dz(void);

#ifdef __cplusplus
}
#endif

#ifndef CADL_CAMERA_NO_IMPL
#include "../src/cadl_camera_core.c"
#endif

#endif /* CADL_CAMERA_H */

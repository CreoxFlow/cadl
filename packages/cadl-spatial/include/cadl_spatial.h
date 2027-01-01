/* CADL Official Package: cadl-spatial
 * 2D spatial hash grid, 2D quadtree, and 3D BVH (sphere overlap + raycast).
 */
#ifndef CADL_SPATIAL_H
#define CADL_SPATIAL_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void    cadl_sp_reset(void);

/* 2D Spatial Hash Grid */
void    cadl_sp_hash_init(float cell_size);
void    cadl_sp_hash_clear(void);
void    cadl_sp_hash_insert(int32_t entity_id, float x, float y);
int32_t cadl_sp_hash_query_radius(float cx, float cy, float radius);

/* 2D Quadtree */
void    cadl_sp_qt_init(float min_x, float min_y, float max_x, float max_y);
void    cadl_sp_qt_insert(int32_t entity_id, float x, float y);
int32_t cadl_sp_qt_query_aabb(float min_x, float min_y, float max_x, float max_y);

/* 3D BVH */
void    cadl_sp_bvh_clear(void);
void    cadl_sp_bvh_add_aabb(int32_t entity_id, float min_x, float min_y, float min_z,
                             float max_x, float max_y, float max_z);
void    cadl_sp_bvh_build(void);
int32_t cadl_sp_bvh_query_sphere(float cx, float cy, float cz, float radius);
int32_t cadl_sp_bvh_raycast(float ox, float oy, float oz, float dx, float dy, float dz, float max_dist);
float   cadl_sp_bvh_ray_hit_dist(void);

/* Shared query result buffer */
int32_t cadl_sp_hit_count(void);
int32_t cadl_sp_hit_id(int32_t idx);

#ifdef __cplusplus
}
#endif

#ifndef CADL_SPATIAL_NO_IMPL
#include "../src/cadl_spatial_core.c"
#endif

#endif /* CADL_SPATIAL_H */

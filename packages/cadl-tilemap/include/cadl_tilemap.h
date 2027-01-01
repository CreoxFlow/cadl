/* CADL Official Package: cadl-tilemap
 * Direct Tiled (.tmj) & LDtk (.ldtk) map loader with greedy-merged
 * collision AABBs and entity spawn-point extraction.
 */
#ifndef CADL_TILEMAP_H
#define CADL_TILEMAP_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void        cadl_tm_reset(void);
int32_t     cadl_tm_load_tiled_json(const char *path);
int32_t     cadl_tm_load_ldtk_json(const char *path);

int32_t     cadl_tm_width(int32_t map);
int32_t     cadl_tm_height(int32_t map);
int32_t     cadl_tm_tile_size(int32_t map);
int32_t     cadl_tm_tile_at(int32_t map, int32_t tx, int32_t ty);
int32_t     cadl_tm_is_solid_world(int32_t map, float wx, float wy);

/* Auto-generated greedy-merged collision AABBs (ready for cadl-physics) */
int32_t     cadl_tm_collider_count(int32_t map);
float       cadl_tm_collider_x(int32_t map, int32_t idx);
float       cadl_tm_collider_y(int32_t map, int32_t idx);
float       cadl_tm_collider_w(int32_t map, int32_t idx);
float       cadl_tm_collider_h(int32_t map, int32_t idx);

/* Extracted entity spawn points */
int32_t     cadl_tm_spawn_count(int32_t map);
const char *cadl_tm_spawn_name(int32_t map, int32_t idx);
float       cadl_tm_spawn_x(int32_t map, int32_t idx);
float       cadl_tm_spawn_y(int32_t map, int32_t idx);

#ifdef __cplusplus
}
#endif

#ifndef CADL_TILEMAP_NO_IMPL
#include "../src/cadl_tilemap_core.c"
#endif

#endif /* CADL_TILEMAP_H */

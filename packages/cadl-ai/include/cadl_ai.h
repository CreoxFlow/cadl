/* CADL Official Package: cadl-ai
 * A* grid pathfinding, O(1) swarm flow fields, steering/boids,
 * and lightweight behavior trees (Selector, Sequence, Inverter, Leaf).
 */
#ifndef CADL_AI_H
#define CADL_AI_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void    cadl_ai_reset(void);

/* Grid & A* Pathfinding */
int32_t cadl_ai_grid_create(int32_t w, int32_t h);
void    cadl_ai_grid_set_solid(int32_t g, int32_t x, int32_t y, int32_t solid);
int32_t cadl_ai_astar_find(int32_t g, int32_t sx, int32_t sy, int32_t gx, int32_t gy);
int32_t cadl_ai_path_len(void);
int32_t cadl_ai_path_x(int32_t idx);
int32_t cadl_ai_path_y(int32_t idx);

/* Swarm Flow Fields (BFS integration + gradient vectors) */
void    cadl_ai_flow_build(int32_t g, int32_t gx, int32_t gy);
float   cadl_ai_flow_dir_x(int32_t g, int32_t x, int32_t y);
float   cadl_ai_flow_dir_y(int32_t g, int32_t x, int32_t y);
int32_t cadl_ai_flow_dist(int32_t g, int32_t x, int32_t y);

/* Steering / Boids Helpers */
void    cadl_ai_steer_seek(float px, float py, float vx, float vy, float tx, float ty, float max_spd, float max_force);
void    cadl_ai_steer_arrive(float px, float py, float vx, float vy, float tx, float ty, float max_spd, float slow_radius);
float   cadl_ai_steer_fx(void);
float   cadl_ai_steer_fy(void);

/* Behavior Tree: 0=LEAF, 1=SEQUENCE, 2=SELECTOR, 3=INVERTER */
/* Status: 0=FAILURE, 1=SUCCESS, 2=RUNNING */
int32_t cadl_ai_bt_create(void);
int32_t cadl_ai_bt_add_node(int32_t bt, int32_t kind, int32_t parent_idx);
void    cadl_ai_bt_set_leaf(int32_t bt, int32_t node_idx, int32_t status);
int32_t cadl_ai_bt_tick(int32_t bt);

#ifdef __cplusplus
}
#endif

#ifndef CADL_AI_NO_IMPL
#include "../src/cadl_ai_core.c"
#endif

#endif /* CADL_AI_H */

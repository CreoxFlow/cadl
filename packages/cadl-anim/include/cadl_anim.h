/* CADL Official Package: cadl-anim
 * 2D sprite-sheet state machines, 3D skeletal pose blending,
 * 2-bone analytical IK, and multi-joint FABRIK IK solver.
 */
#ifndef CADL_ANIM_H
#define CADL_ANIM_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void    cadl_anim_reset(void);

/* 2D Sprite-Sheet State Machine */
int32_t cadl_anim_sprite_create(int32_t sheet_cols, int32_t sheet_rows);
int32_t cadl_anim_sprite_add_state(int32_t sm, const char *name, int32_t start_frame,
                                   int32_t frame_count, float fps, int32_t loop);
void    cadl_anim_sprite_play(int32_t sm, const char *name);
void    cadl_anim_sprite_update(int32_t sm, float dt);
int32_t cadl_anim_sprite_frame(int32_t sm);
int32_t cadl_anim_sprite_finished(int32_t sm);
float   cadl_anim_sprite_u0(int32_t sm);
float   cadl_anim_sprite_v0(int32_t sm);
float   cadl_anim_sprite_u1(int32_t sm);
float   cadl_anim_sprite_v1(int32_t sm);

/* 3D Skeletal Pose Blending (pairs with cadl-assets glTF joint counts) */
int32_t cadl_anim_skel_create(int32_t joint_count);
void    cadl_anim_skel_set_pose(int32_t sk, int32_t slot, int32_t joint, float x, float y, float z);
void    cadl_anim_skel_blend(int32_t sk, int32_t slot_a, int32_t slot_b, float weight);
float   cadl_anim_skel_out_x(int32_t sk, int32_t joint);
float   cadl_anim_skel_out_y(int32_t sk, int32_t joint);
float   cadl_anim_skel_out_z(int32_t sk, int32_t joint);

/* 2-Bone Analytical IK & Multi-Joint FABRIK IK */
void    cadl_anim_ik2_solve(float root_x, float root_y, float root_z,
                            float len1, float len2,
                            float tgt_x, float tgt_y, float tgt_z,
                            float pole_x, float pole_y, float pole_z);
float   cadl_anim_ik2_mid_x(void);
float   cadl_anim_ik2_mid_y(void);
float   cadl_anim_ik2_mid_z(void);
float   cadl_anim_ik2_end_x(void);
float   cadl_anim_ik2_end_y(void);
float   cadl_anim_ik2_end_z(void);

int32_t cadl_anim_fabrik_create(int32_t joint_count);
void    cadl_anim_fabrik_set_joint(int32_t ch, int32_t idx, float x, float y, float z);
int32_t cadl_anim_fabrik_solve(int32_t ch, float tgt_x, float tgt_y, float tgt_z,
                               int32_t max_iters, float tolerance);
float   cadl_anim_fabrik_x(int32_t ch, int32_t idx);
float   cadl_anim_fabrik_y(int32_t ch, int32_t idx);
float   cadl_anim_fabrik_z(int32_t ch, int32_t idx);

#ifdef __cplusplus
}
#endif

#ifndef CADL_ANIM_NO_IMPL
#include "../src/cadl_anim_core.c"
#endif

#endif /* CADL_ANIM_H */

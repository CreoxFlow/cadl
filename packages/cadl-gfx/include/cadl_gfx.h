#ifndef CADL_GFX_H
#define CADL_GFX_H

#include <stdint.h>
#include <stdbool.h>

#define GFX_API_VERSION      1200
#define GFX_GL_MAJOR         3
#define GFX_GL_MINOR         3
#define GFX_GLSL_VERSION     330
#define GFX_MAX_MESHES       1024
#define GFX_MAX_SHADERS      128
#define GFX_MAX_INSTANCES    65536
#define GFX_SHADOW_MAP_SIZE  2048

typedef struct GfxVec3 {
    float x;
    float y;
    float z;
} GfxVec3;

typedef struct GfxColor {
    float r;
    float g;
    float b;
} GfxColor;

typedef struct GfxMaterial {
    float albedo_r;
    float albedo_g;
    float albedo_b;
    float metallic;
    float roughness;
    float ao;
    float emissive;
} GfxMaterial;

typedef struct GfxCamera {
    float eye_x;
    float eye_y;
    float eye_z;
    float target_x;
    float target_y;
    float target_z;
    float fov_deg;
    float near_plane;
    float far_plane;
} GfxCamera;

typedef struct GfxDirLight {
    float dir_x;
    float dir_y;
    float dir_z;
    float color_r;
    float color_g;
    float color_b;
    float intensity;
    bool cast_shadows;
} GfxDirLight;

typedef struct GfxSkyParams {
    float zenith_r;
    float zenith_g;
    float zenith_b;
    float horizon_r;
    float horizon_g;
    float horizon_b;
    float ground_r;
    float ground_g;
    float ground_b;
    float sun_x;
    float sun_y;
    float sun_z;
    float sun_intensity;
} GfxSkyParams;

typedef struct GfxInstance {
    float px;
    float py;
    float pz;
    float rot_y;
    float sx;
    float sy;
    float sz;
    float r;
    float g;
    float b;
} GfxInstance;

typedef struct GfxStats {
    int32_t gl_major;
    int32_t gl_minor;
    bool is_core_profile;
    bool headless;
    int32_t draw_calls;
    int32_t instanced_draw_calls;
    int32_t total_instances;
    int32_t triangles_submitted;
    int32_t active_meshes;
    int32_t active_shaders;
    bool shadow_pass_completed;
    bool sky_dome_drawn;
    bool sky_cull_disabled;
} GfxStats;

/* Context & frame lifecycle */
int32_t gfx_init(const char *title, int32_t width, int32_t height);
int32_t gfx_init_headless(int32_t width, int32_t height);
void gfx_shutdown(void);
bool gfx_is_open(void);
bool gfx_poll_events(void);
void gfx_begin_frame(float r, float g, float b);
void gfx_end_frame(void);

/* Camera, PBR directional lighting & 2048x2048 shadow map pass */
void gfx_set_camera(GfxCamera cam);
void gfx_set_dir_light(GfxDirLight light);
void gfx_begin_shadow_pass(void);
void gfx_end_shadow_pass(void);

/* Procedural GLSL 330 atmospheric sky dome (fixed back-face culling) */
void gfx_draw_sky_dome(GfxSkyParams sky);

/* GLSL 330+ Shader pipeline & Sub-100ms Live Hot-Reload (Phase 2B) */
bool gfx_validate_glsl330(const char *src);
int32_t gfx_compile_shader(const char *vert_src, const char *frag_src);
int32_t gfx_load_shader_files(const char *vert_path, const char *frag_path);
int32_t gfx_hot_reload_shader(int32_t handle);
int32_t gfx_hot_reload_all_shaders(void);
int32_t gfx_shader_reload_count(int32_t handle);
int32_t gfx_shader_error_count(int32_t handle);
const char *gfx_shader_last_error(int32_t handle);
bool gfx_use_pbr_shader(int32_t handle);
bool gfx_use_sky_shader(int32_t handle);
void gfx_set_env(float time_sec, float wind_strength, float day_hour);
void gfx_set_cull_face(bool enabled);
void gfx_destroy_shader(int32_t handle);
int32_t gfx_default_pbr_shader(void);
int32_t gfx_default_sky_shader(void);
int32_t gfx_default_shadow_shader(void);

/* VAO / VBO / EBO Procedural Meshes */
int32_t gfx_create_cube_mesh(float size);
int32_t gfx_create_sphere_mesh(float radius, int32_t rings, int32_t sectors);
int32_t gfx_create_plane_mesh(float width, float depth, int32_t subdiv);
float gfx_meadow_height(float x, float z, float hill_amp);
int32_t gfx_create_grass_blade_mesh(float width, float height);
int32_t gfx_create_meadow_terrain_mesh(float size, int32_t subdiv, float hill_amp);
int32_t gfx_create_cone_mesh(float radius, float height, int32_t sectors);
int32_t gfx_create_cylinder_mesh(float radius, float height, int32_t sectors);
int32_t gfx_mesh_vertex_count(int32_t handle);
int32_t gfx_mesh_index_count(int32_t handle);
void gfx_destroy_mesh(int32_t handle);

/* Single & Hardware-Instanced PBR Draw Calls */
void gfx_draw_mesh(int32_t mesh_handle, float px, float py, float pz, float rot_y, float scale, GfxMaterial mat);
void gfx_draw_mesh_scaled(int32_t mesh_handle, float px, float py, float pz, float rot_y, float sx, float sy, float sz, GfxMaterial mat);
void gfx_instance_begin(int32_t mesh_handle);
bool gfx_instance_push(GfxInstance inst);
int32_t gfx_instance_flush(GfxMaterial mat);

/* Diagnostics & matrix verification */
GfxStats gfx_get_stats(void);
float gfx_view_proj_checksum(void);
float gfx_light_space_checksum(void);


/* v14D Game Input, Window Title & OpenGL 3.3 Core 2D HUD Overlay */
bool gfx_key_down(int32_t vk);
void gfx_set_mouse_locked(bool locked);
bool gfx_is_mouse_locked(void);
float gfx_mouse_dx(void);
float gfx_mouse_dy(void);
void gfx_set_title(const char *title);
void gfx_hud_rect(float x, float y, float w, float h, float r, float g, float b, float a);
void gfx_hud_bar(float x, float y, float w, float h, float ratio, float r, float g, float b);
void gfx_hud_text(float x, float y, float scale, float r, float g, float b, const char *text);


/* v15B Unified CPU+GPU Shader Binding & Typed Uniforms (Hot-Reload Capable) */
int32_t gfx_use_unified_shader(const char *name, const char *vert_src, const char *frag_src);
void gfx_uniform_f32(int32_t prog, const char *name, float v);
void gfx_uniform_i32(int32_t prog, const char *name, int32_t v);
void gfx_uniform_vec2(int32_t prog, const char *name, float x, float y);
void gfx_uniform_vec3(int32_t prog, const char *name, float x, float y, float z);
void gfx_uniform_vec4(int32_t prog, const char *name, float x, float y, float z, float w);
void gfx_uniform_mat4(int32_t prog, const char *name, const float *m16);


/* v15C Live 16.6 ms Frame-Budget Profiler HUD Overlay (--profile) */
void gfx_draw_profile_hud(float frame_ms, int32_t zone_count, const char **names, const float *ms_vals);

#endif /* CADL_GFX_H */

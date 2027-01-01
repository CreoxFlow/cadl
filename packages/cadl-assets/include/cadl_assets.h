/* CADL v16C Official Package: cadl-assets
 * Clean C99 interface wrapping cgltf, stb_image, stb_truetype, and miniaudio
 * with built-in zero-dependency fallbacks for headless & portable builds.
 *
 * To enable full vendored libraries, place headers in vendor/ and compile with:
 *   -DCADL_USE_CGLTF -DCADL_USE_STB_IMAGE -DCADL_USE_STB_TRUETYPE -DCADL_USE_MINIAUDIO
 */
#ifndef CADL_ASSETS_H
#define CADL_ASSETS_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/* --- 3D Meshes & Skeletal Rigs (cgltf) --- */
int32_t cadl_assets_load_gltf(const char *path);
int32_t cadl_assets_mesh_vertex_count(int32_t mesh_id);
int32_t cadl_assets_mesh_index_count(int32_t mesh_id);
int32_t cadl_assets_mesh_joint_count(int32_t mesh_id);
void    cadl_assets_mesh_free(int32_t mesh_id);

/* --- Textures & Images (stb_image) --- */
int32_t cadl_assets_load_image(const char *path);
int32_t cadl_assets_image_width(int32_t img_id);
int32_t cadl_assets_image_height(int32_t img_id);
int32_t cadl_assets_image_channels(int32_t img_id);
int32_t cadl_assets_image_pixel_rgba(int32_t img_id, int32_t x, int32_t y);
void    cadl_assets_image_free(int32_t img_id);

/* --- Scalable UI Fonts (stb_truetype) --- */
int32_t cadl_assets_load_font(const char *path, float pixel_height);
float   cadl_assets_font_measure_width(int32_t font_id, const char *text);
float   cadl_assets_font_line_height(int32_t font_id);
int32_t cadl_assets_font_atlas_size(int32_t font_id);
void    cadl_assets_font_free(int32_t font_id);

/* --- Streaming & 3D Spatial Audio (miniaudio) --- */
int32_t cadl_assets_load_audio(const char *path);
int32_t cadl_assets_audio_sample_rate(int32_t clip_id);
int32_t cadl_assets_audio_channels(int32_t clip_id);
int32_t cadl_assets_audio_frames(int32_t clip_id);
void    cadl_assets_audio_set_listener(float x, float y, float z, float fwd_x, float fwd_z);
int32_t cadl_assets_audio_play_3d(int32_t clip_id, float x, float y, float z, float volume);
float   cadl_assets_audio_voice_gain(int32_t voice_id);
float   cadl_assets_audio_voice_pan(int32_t voice_id);
void    cadl_assets_audio_free(int32_t clip_id);

#ifdef __cplusplus
}
#endif

#ifndef CADL_ASSETS_NO_IMPL
#include "../src/cadl_assets_core.c"
#endif

#endif /* CADL_ASSETS_H */

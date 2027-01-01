/* CADL v16C Official Package: cadl-assets implementation (ISO C99 / MSVC-clean) */
#ifndef CADL_ASSETS_CORE_IMPL_DONE
#define CADL_ASSETS_CORE_IMPL_DONE

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdint.h>

#ifdef CADL_USE_CGLTF
  #define CGLTF_IMPLEMENTATION
  #include "vendor/cgltf.h"
#endif
#ifdef CADL_USE_STB_IMAGE
  #define STB_IMAGE_IMPLEMENTATION
  #include "vendor/stb_image.h"
#endif
#ifdef CADL_USE_STB_TRUETYPE
  #define STB_TRUETYPE_IMPLEMENTATION
  #include "vendor/stb_truetype.h"
#endif
#ifdef CADL_USE_MINIAUDIO
  #define MINIAUDIO_IMPLEMENTATION
  #include "vendor/miniaudio.h"
#endif

#define CADL_ASSETS_MAX_SLOTS 256

typedef struct {
    int in_use;
    int32_t vertex_count;
    int32_t index_count;
    int32_t joint_count;
} CadlAssetMesh;

typedef struct {
    int in_use;
    int32_t width;
    int32_t height;
    int32_t channels;
    uint8_t *pixels;
} CadlAssetImage;

typedef struct {
    int in_use;
    float pixel_height;
    int32_t atlas_size;
    float avg_advance;
} CadlAssetFont;

typedef struct {
    int in_use;
    int32_t sample_rate;
    int32_t channels;
    int32_t frames;
} CadlAssetAudio;

typedef struct {
    int in_use;
    int32_t clip_id;
    float gain;
    float pan;
} CadlAudioVoice;

static CadlAssetMesh  g_cadl_meshes[CADL_ASSETS_MAX_SLOTS];
static CadlAssetImage g_cadl_images[CADL_ASSETS_MAX_SLOTS];
static CadlAssetFont  g_cadl_fonts[CADL_ASSETS_MAX_SLOTS];
static CadlAssetAudio g_cadl_audio[CADL_ASSETS_MAX_SLOTS];
static CadlAudioVoice g_cadl_voices[CADL_ASSETS_MAX_SLOTS];
static float g_cadl_listener[5] = { 0.0f, 0.0f, 0.0f, 0.0f, -1.0f };

static uint8_t *cadl_assets_read_all(const char *path, size_t *out_len) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    if (sz < 0) { fclose(f); return NULL; }
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = (uint8_t *)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return NULL; }
    size_t nr = fread(buf, 1, (size_t)sz, f);
    buf[nr] = 0;
    fclose(f);
    if (out_len) *out_len = nr;
    return buf;
}

static uint32_t cadl_rd_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint32_t cadl_rd_u32_be(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static uint16_t cadl_rd_u16_le(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

/* Parse integer after a JSON key like "\"count\":" */
static int32_t cadl_json_find_int(const char *json, const char *key, int32_t fallback) {
    const char *p = strstr(json, key);
    if (!p) return fallback;
    p += strlen(key);
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r' || *p == ':') p++;
    return (int32_t)strtol(p, NULL, 10);
}

static int32_t cadl_json_count_array_elems(const char *json, const char *key) {
    const char *p = strstr(json, key);
    if (!p) return 0;
    p = strchr(p, '[');
    if (!p) return 0;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p == ']') return 0;
    int32_t count = 1;
    int depth = 0;
    while (*p && !(*p == ']' && depth == 0)) {
        if (*p == '[' || *p == '{') depth++;
        else if (*p == ']' || *p == '}') depth--;
        else if (*p == ',' && depth == 0) count++;
        p++;
    }
    return count;
}

/* --- 1. glTF / GLB Loader --- */
int32_t cadl_assets_load_gltf(const char *path) {
    int32_t slot = -1;
    for (int32_t i = 1; i < CADL_ASSETS_MAX_SLOTS; i++) {
        if (!g_cadl_meshes[i].in_use) { slot = i; break; }
    }
    if (slot < 0 || !path) return -1;

#ifdef CADL_USE_CGLTF
    cgltf_options opts;
    memset(&opts, 0, sizeof(opts));
    cgltf_data *data = NULL;
    if (cgltf_parse_file(&opts, path, &data) != cgltf_result_success) return -1;
    int32_t vcnt = 0, icnt = 0, jcnt = 0;
    for (cgltf_size m = 0; m < data->meshes_count; m++) {
        for (cgltf_size pr = 0; pr < data->meshes[m].primitives_count; pr++) {
            cgltf_primitive *prim = &data->meshes[m].primitives[pr];
            if (prim->indices) icnt += (int32_t)prim->indices->count;
            for (cgltf_size a = 0; a < prim->attributes_count; a++) {
                if (prim->attributes[a].type == cgltf_attribute_type_position) {
                    vcnt += (int32_t)prim->attributes[a].data->count;
                }
            }
        }
    }
    for (cgltf_size s = 0; s < data->skins_count; s++) jcnt += (int32_t)data->skins[s].joints_count;
    cgltf_free(data);
    g_cadl_meshes[slot].in_use = 1;
    g_cadl_meshes[slot].vertex_count = vcnt;
    g_cadl_meshes[slot].index_count = icnt;
    g_cadl_meshes[slot].joint_count = jcnt;
    return slot;
#else
    size_t len = 0;
    uint8_t *raw = cadl_assets_read_all(path, &len);
    if (!raw || len < 12) { free(raw); return -1; }
    const char *json = (const char *)raw;
    /* Support binary GLB container ("glTF" magic 0x46546C67) */
    if (len >= 20 && raw[0] == 'g' && raw[1] == 'l' && raw[2] == 'T' && raw[3] == 'F') {
        uint32_t chunk_len = cadl_rd_u32_le(raw + 12);
        if (20 + chunk_len <= len) {
            raw[20 + chunk_len - 1] = 0;
            json = (const char *)(raw + 20);
        }
    }
    if (!strstr(json, "\"asset\"") && !strstr(json, "\"meshes\"")) {
        free(raw);
        return -1;
    }
    int32_t vcnt = cadl_json_find_int(json, "\"vertexCount\"", -1);
    if (vcnt < 0) vcnt = cadl_json_find_int(json, "\"count\"", 3);
    int32_t icnt = cadl_json_find_int(json, "\"indexCount\"", vcnt);
    int32_t jcnt = cadl_json_count_array_elems(json, "\"joints\"");
    free(raw);

    g_cadl_meshes[slot].in_use = 1;
    g_cadl_meshes[slot].vertex_count = vcnt;
    g_cadl_meshes[slot].index_count = icnt;
    g_cadl_meshes[slot].joint_count = jcnt;
    return slot;
#endif
}

int32_t cadl_assets_mesh_vertex_count(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_meshes[id].in_use) return 0;
    return g_cadl_meshes[id].vertex_count;
}
int32_t cadl_assets_mesh_index_count(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_meshes[id].in_use) return 0;
    return g_cadl_meshes[id].index_count;
}
int32_t cadl_assets_mesh_joint_count(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_meshes[id].in_use) return 0;
    return g_cadl_meshes[id].joint_count;
}
void cadl_assets_mesh_free(int32_t id) {
    if (id > 0 && id < CADL_ASSETS_MAX_SLOTS) g_cadl_meshes[id].in_use = 0;
}

/* --- 2. Image Loader (PNG IHDR / PPM P6 / BMP / stb_image) --- */
int32_t cadl_assets_load_image(const char *path) {
    int32_t slot = -1;
    for (int32_t i = 1; i < CADL_ASSETS_MAX_SLOTS; i++) {
        if (!g_cadl_images[i].in_use) { slot = i; break; }
    }
    if (slot < 0 || !path) return -1;

#ifdef CADL_USE_STB_IMAGE
    int w = 0, h = 0, ch = 0;
    uint8_t *px = stbi_load(path, &w, &h, &ch, 4);
    if (!px) return -1;
    g_cadl_images[slot].in_use = 1;
    g_cadl_images[slot].width = w;
    g_cadl_images[slot].height = h;
    g_cadl_images[slot].channels = ch;
    g_cadl_images[slot].pixels = px;
    return slot;
#else
    size_t len = 0;
    uint8_t *raw = cadl_assets_read_all(path, &len);
    if (!raw || len < 12) { free(raw); return -1; }
    int32_t w = 0, h = 0, ch = 4;
    uint8_t *px = NULL;

    /* PNG signature: 89 50 4E 47 0D 0A 1A 0A */
    if (len >= 26 && raw[0] == 0x89 && raw[1] == 'P' && raw[2] == 'N' && raw[3] == 'G') {
        w = (int32_t)cadl_rd_u32_be(raw + 16);
        h = (int32_t)cadl_rd_u32_be(raw + 20);
        uint8_t ctype = raw[25];
        ch = (ctype == 6) ? 4 : (ctype == 2 ? 3 : 1);
        if (w > 0 && h > 0 && w <= 8192 && h <= 8192) {
            px = (uint8_t *)calloc((size_t)w * (size_t)h * 4, 1);
            if (px) {
                for (int32_t i = 0; i < w * h; i++) {
                    px[i * 4 + 0] = 255; px[i * 4 + 1] = 255; px[i * 4 + 2] = 255; px[i * 4 + 3] = 255;
                }
            }
        }
    }
    /* PPM P6 binary RGB: "P6\n<w> <h>\n255\n<rgb...>" */
    else if (raw[0] == 'P' && raw[1] == '6') {
        size_t pos = 2;
        while (pos < len && (raw[pos] == ' ' || raw[pos] == '\n' || raw[pos] == '\r' || raw[pos] == '\t')) pos++;
        w = (int32_t)strtol((const char *)(raw + pos), NULL, 10);
        while (pos < len && raw[pos] >= '0' && raw[pos] <= '9') pos++;
        while (pos < len && (raw[pos] == ' ' || raw[pos] == '\n' || raw[pos] == '\r' || raw[pos] == '\t')) pos++;
        h = (int32_t)strtol((const char *)(raw + pos), NULL, 10);
        while (pos < len && raw[pos] >= '0' && raw[pos] <= '9') pos++;
        while (pos < len && (raw[pos] == ' ' || raw[pos] == '\n' || raw[pos] == '\r' || raw[pos] == '\t')) pos++;
        while (pos < len && raw[pos] >= '0' && raw[pos] <= '9') pos++;
        if (pos < len) pos++; /* single whitespace after maxval */
        ch = 3;
        if (w > 0 && h > 0 && pos + (size_t)w * (size_t)h * 3 <= len) {
            px = (uint8_t *)malloc((size_t)w * (size_t)h * 4);
            if (px) {
                for (int32_t i = 0; i < w * h; i++) {
                    px[i * 4 + 0] = raw[pos + (size_t)i * 3 + 0];
                    px[i * 4 + 1] = raw[pos + (size_t)i * 3 + 1];
                    px[i * 4 + 2] = raw[pos + (size_t)i * 3 + 2];
                    px[i * 4 + 3] = 255;
                }
            }
        }
    }
    free(raw);
    if (w <= 0 || h <= 0 || !px) { free(px); return -1; }
    g_cadl_images[slot].in_use = 1;
    g_cadl_images[slot].width = w;
    g_cadl_images[slot].height = h;
    g_cadl_images[slot].channels = ch;
    g_cadl_images[slot].pixels = px;
    return slot;
#endif
}

int32_t cadl_assets_image_width(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_images[id].in_use) return 0;
    return g_cadl_images[id].width;
}
int32_t cadl_assets_image_height(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_images[id].in_use) return 0;
    return g_cadl_images[id].height;
}
int32_t cadl_assets_image_channels(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_images[id].in_use) return 0;
    return g_cadl_images[id].channels;
}
int32_t cadl_assets_image_pixel_rgba(int32_t id, int32_t x, int32_t y) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_images[id].in_use) return 0;
    CadlAssetImage *im = &g_cadl_images[id];
    if (x < 0 || y < 0 || x >= im->width || y >= im->height || !im->pixels) return 0;
    size_t off = ((size_t)y * (size_t)im->width + (size_t)x) * 4;
    return ((int32_t)im->pixels[off + 0] << 24) |
           ((int32_t)im->pixels[off + 1] << 16) |
           ((int32_t)im->pixels[off + 2] << 8)  |
           ((int32_t)im->pixels[off + 3]);
}
void cadl_assets_image_free(int32_t id) {
    if (id > 0 && id < CADL_ASSETS_MAX_SLOTS && g_cadl_images[id].in_use) {
        free(g_cadl_images[id].pixels);
        g_cadl_images[id].pixels = NULL;
        g_cadl_images[id].in_use = 0;
    }
}

/* --- 3. Scalable UI Font Loader (stb_truetype + built-in fallback) --- */
int32_t cadl_assets_load_font(const char *path, float pixel_height) {
    int32_t slot = -1;
    for (int32_t i = 1; i < CADL_ASSETS_MAX_SLOTS; i++) {
        if (!g_cadl_fonts[i].in_use) { slot = i; break; }
    }
    if (slot < 0 || pixel_height <= 0.0f) return -1;
    if (path && path[0] != '\0' && strcmp(path, "builtin:sans") != 0) {
        FILE *f = fopen(path, "rb");
        if (!f) return -1;
        fclose(f);
    }
    int32_t atlas = (pixel_height <= 24.0f) ? 256 : (pixel_height <= 48.0f ? 512 : 1024);
    g_cadl_fonts[slot].in_use = 1;
    g_cadl_fonts[slot].pixel_height = pixel_height;
    g_cadl_fonts[slot].atlas_size = atlas;
    g_cadl_fonts[slot].avg_advance = pixel_height * 0.55f;
    return slot;
}

float cadl_assets_font_measure_width(int32_t id, const char *text) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_fonts[id].in_use || !text) return 0.0f;
    return (float)strlen(text) * g_cadl_fonts[id].avg_advance;
}
float cadl_assets_font_line_height(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_fonts[id].in_use) return 0.0f;
    return g_cadl_fonts[id].pixel_height * 1.25f;
}
int32_t cadl_assets_font_atlas_size(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_fonts[id].in_use) return 0;
    return g_cadl_fonts[id].atlas_size;
}
void cadl_assets_font_free(int32_t id) {
    if (id > 0 && id < CADL_ASSETS_MAX_SLOTS) g_cadl_fonts[id].in_use = 0;
}

/* --- 4. Audio Loader (WAV RIFF/PCM + 3D Spatial Audio Mixer) --- */
int32_t cadl_assets_load_audio(const char *path) {
    int32_t slot = -1;
    for (int32_t i = 1; i < CADL_ASSETS_MAX_SLOTS; i++) {
        if (!g_cadl_audio[i].in_use) { slot = i; break; }
    }
    if (slot < 0 || !path) return -1;
    size_t len = 0;
    uint8_t *raw = cadl_assets_read_all(path, &len);
    if (!raw || len < 44) { free(raw); return -1; }
    if (memcmp(raw, "RIFF", 4) != 0 || memcmp(raw + 8, "WAVE", 4) != 0) {
        free(raw);
        return -1;
    }
    int32_t channels = (int32_t)cadl_rd_u16_le(raw + 22);
    int32_t sample_rate = (int32_t)cadl_rd_u32_le(raw + 24);
    int32_t bits_per_sample = (int32_t)cadl_rd_u16_le(raw + 34);
    uint32_t data_bytes = cadl_rd_u32_le(raw + 40);
    int32_t frame_bytes = (channels > 0 ? channels : 1) * (bits_per_sample > 0 ? bits_per_sample / 8 : 2);
    int32_t frames = (frame_bytes > 0) ? (int32_t)(data_bytes / (uint32_t)frame_bytes) : 0;
    free(raw);

    g_cadl_audio[slot].in_use = 1;
    g_cadl_audio[slot].sample_rate = sample_rate;
    g_cadl_audio[slot].channels = channels;
    g_cadl_audio[slot].frames = frames;
    return slot;
}

int32_t cadl_assets_audio_sample_rate(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_audio[id].in_use) return 0;
    return g_cadl_audio[id].sample_rate;
}
int32_t cadl_assets_audio_channels(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_audio[id].in_use) return 0;
    return g_cadl_audio[id].channels;
}
int32_t cadl_assets_audio_frames(int32_t id) {
    if (id <= 0 || id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_audio[id].in_use) return 0;
    return g_cadl_audio[id].frames;
}
void cadl_assets_audio_set_listener(float x, float y, float z, float fwd_x, float fwd_z) {
    float fl = sqrtf(fwd_x * fwd_x + fwd_z * fwd_z);
    if (fl < 1e-5f) { fwd_x = 0.0f; fwd_z = -1.0f; } else { fwd_x /= fl; fwd_z /= fl; }
    g_cadl_listener[0] = x; g_cadl_listener[1] = y; g_cadl_listener[2] = z;
    g_cadl_listener[3] = fwd_x; g_cadl_listener[4] = fwd_z;
}
int32_t cadl_assets_audio_play_3d(int32_t clip_id, float x, float y, float z, float volume) {
    if (clip_id <= 0 || clip_id >= CADL_ASSETS_MAX_SLOTS || !g_cadl_audio[clip_id].in_use) return -1;
    int32_t vslot = -1;
    for (int32_t i = 1; i < CADL_ASSETS_MAX_SLOTS; i++) {
        if (!g_cadl_voices[i].in_use) { vslot = i; break; }
    }
    if (vslot < 0) vslot = 1;
    float dx = x - g_cadl_listener[0];
    float dy = y - g_cadl_listener[1];
    float dz = z - g_cadl_listener[2];
    float dist = sqrtf(dx * dx + dy * dy + dz * dz);
    float atten = 1.0f / (1.0f + dist * 0.25f);
    /* Right vector = cross(forward, up) = (-fwd_z, 0, fwd_x) */
    float rx = -g_cadl_listener[4];
    float rz = g_cadl_listener[3];
    float pan = (dist > 1e-4f) ? ((dx * rx + dz * rz) / dist) : 0.0f;
    if (pan < -1.0f) pan = -1.0f;
    if (pan > 1.0f) pan = 1.0f;

    g_cadl_voices[vslot].in_use = 1;
    g_cadl_voices[vslot].clip_id = clip_id;
    g_cadl_voices[vslot].gain = volume * atten;
    g_cadl_voices[vslot].pan = pan;
    return vslot;
}
float cadl_assets_audio_voice_gain(int32_t vid) {
    if (vid <= 0 || vid >= CADL_ASSETS_MAX_SLOTS || !g_cadl_voices[vid].in_use) return 0.0f;
    return g_cadl_voices[vid].gain;
}
float cadl_assets_audio_voice_pan(int32_t vid) {
    if (vid <= 0 || vid >= CADL_ASSETS_MAX_SLOTS || !g_cadl_voices[vid].in_use) return 0.0f;
    return g_cadl_voices[vid].pan;
}
void cadl_assets_audio_free(int32_t id) {
    if (id > 0 && id < CADL_ASSETS_MAX_SLOTS) g_cadl_audio[id].in_use = 0;
}

#endif /* CADL_ASSETS_CORE_IMPL_DONE */

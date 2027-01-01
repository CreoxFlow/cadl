/* cadl-noise C99 implementation (GCC/Clang/MSVC portable) */
#include <math.h>
#include <stdint.h>

static uint32_t cadl_ns_hash3(int32_t x, int32_t y, int32_t z, int32_t seed) {
    uint32_t h = (uint32_t)seed * 374761393u;
    h ^= (uint32_t)x * 668265263u;
    h ^= (uint32_t)y * 2246822519u;
    h ^= (uint32_t)z * 3266489917u;
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}

static float cadl_ns_fade(float t) { return t * t * t * (t * (t * 6.0f - 15.0f) + 10.0f); }
static float cadl_ns_lerp(float a, float b, float t) { return a + (b - a) * t; }

static float cadl_ns_grad2(uint32_t h, float dx, float dy) {
    static const float gx[8] = { 1.0f, -1.0f, 1.0f, -1.0f, 1.0f, -1.0f, 0.0f, 0.0f };
    static const float gy[8] = { 1.0f,  1.0f,-1.0f, -1.0f, 0.0f,  0.0f, 1.0f,-1.0f };
    uint32_t i = h & 7u;
    return gx[i] * dx + gy[i] * dy;
}

static float cadl_ns_grad3(uint32_t h, float dx, float dy, float dz) {
    static const float g[12][3] = {
        {1,1,0},{-1,1,0},{1,-1,0},{-1,-1,0},
        {1,0,1},{-1,0,1},{1,0,-1},{-1,0,-1},
        {0,1,1},{0,-1,1},{0,1,-1},{0,-1,-1}
    };
    uint32_t i = h % 12u;
    return g[i][0] * dx + g[i][1] * dy + g[i][2] * dz;
}

float cadl_noise_perlin2(float x, float y, int32_t seed) {
    int32_t xi = (int32_t)floorf(x), yi = (int32_t)floorf(y);
    float xf = x - (float)xi, yf = y - (float)yi;
    float u = cadl_ns_fade(xf), v = cadl_ns_fade(yf);
    float n00 = cadl_ns_grad2(cadl_ns_hash3(xi,     yi,     0, seed), xf,        yf);
    float n10 = cadl_ns_grad2(cadl_ns_hash3(xi + 1, yi,     0, seed), xf - 1.0f, yf);
    float n01 = cadl_ns_grad2(cadl_ns_hash3(xi,     yi + 1, 0, seed), xf,        yf - 1.0f);
    float n11 = cadl_ns_grad2(cadl_ns_hash3(xi + 1, yi + 1, 0, seed), xf - 1.0f, yf - 1.0f);
    return cadl_ns_lerp(cadl_ns_lerp(n00, n10, u), cadl_ns_lerp(n01, n11, u), v);
}

float cadl_noise_perlin3(float x, float y, float z, int32_t seed) {
    int32_t xi = (int32_t)floorf(x), yi = (int32_t)floorf(y), zi = (int32_t)floorf(z);
    float xf = x - (float)xi, yf = y - (float)yi, zf = z - (float)zi;
    float u = cadl_ns_fade(xf), v = cadl_ns_fade(yf), w = cadl_ns_fade(zf);
    float c000 = cadl_ns_grad3(cadl_ns_hash3(xi,   yi,   zi,   seed), xf,      yf,      zf);
    float c100 = cadl_ns_grad3(cadl_ns_hash3(xi+1, yi,   zi,   seed), xf-1.0f, yf,      zf);
    float c010 = cadl_ns_grad3(cadl_ns_hash3(xi,   yi+1, zi,   seed), xf,      yf-1.0f, zf);
    float c110 = cadl_ns_grad3(cadl_ns_hash3(xi+1, yi+1, zi,   seed), xf-1.0f, yf-1.0f, zf);
    float c001 = cadl_ns_grad3(cadl_ns_hash3(xi,   yi,   zi+1, seed), xf,      yf,      zf-1.0f);
    float c101 = cadl_ns_grad3(cadl_ns_hash3(xi+1, yi,   zi+1, seed), xf-1.0f, yf,      zf-1.0f);
    float c011 = cadl_ns_grad3(cadl_ns_hash3(xi,   yi+1, zi+1, seed), xf,      yf-1.0f, zf-1.0f);
    float c111 = cadl_ns_grad3(cadl_ns_hash3(xi+1, yi+1, zi+1, seed), xf-1.0f, yf-1.0f, zf-1.0f);
    float x00 = cadl_ns_lerp(c000, c100, u), x10 = cadl_ns_lerp(c010, c110, u);
    float x01 = cadl_ns_lerp(c001, c101, u), x11 = cadl_ns_lerp(c011, c111, u);
    return cadl_ns_lerp(cadl_ns_lerp(x00, x10, v), cadl_ns_lerp(x01, x11, v), w);
}

float cadl_noise_simplex2(float x, float y, int32_t seed) {
    const float F2 = 0.366025403784f;
    const float G2 = 0.211324865405f;
    float s = (x + y) * F2;
    int32_t i = (int32_t)floorf(x + s), j = (int32_t)floorf(y + s);
    float t = (float)(i + j) * G2;
    float x0 = x - ((float)i - t), y0 = y - ((float)j - t);
    int32_t i1 = x0 > y0 ? 1 : 0, j1 = x0 > y0 ? 0 : 1;
    float x1 = x0 - (float)i1 + G2, y1 = y0 - (float)j1 + G2;
    float x2 = x0 - 1.0f + 2.0f * G2, y2 = y0 - 1.0f + 2.0f * G2;

    float n0 = 0.0f, n1 = 0.0f, n2 = 0.0f;
    float t0 = 0.5f - x0*x0 - y0*y0;
    if (t0 > 0.0f) { t0 *= t0; n0 = t0 * t0 * cadl_ns_grad2(cadl_ns_hash3(i, j, 0, seed), x0, y0); }
    float t1 = 0.5f - x1*x1 - y1*y1;
    if (t1 > 0.0f) { t1 *= t1; n1 = t1 * t1 * cadl_ns_grad2(cadl_ns_hash3(i+i1, j+j1, 0, seed), x1, y1); }
    float t2 = 0.5f - x2*x2 - y2*y2;
    if (t2 > 0.0f) { t2 *= t2; n2 = t2 * t2 * cadl_ns_grad2(cadl_ns_hash3(i+1, j+1, 0, seed), x2, y2); }
    return 45.0f * (n0 + n1 + n2);
}

float cadl_noise_worley2(float x, float y, int32_t seed) {
    int32_t xi = (int32_t)floorf(x), yi = (int32_t)floorf(y);
    float min_d2 = 999.0f;
    for (int32_t dy = -1; dy <= 1; dy++) {
        for (int32_t dx = -1; dx <= 1; dx++) {
            int32_t cx = xi + dx, cy = yi + dy;
            uint32_t h1 = cadl_ns_hash3(cx, cy, 17, seed);
            uint32_t h2 = cadl_ns_hash3(cx, cy, 53, seed);
            float px = (float)cx + ((float)(h1 & 0xFFFFu) / 65535.0f);
            float py = (float)cy + ((float)(h2 & 0xFFFFu) / 65535.0f);
            float d2 = (px - x)*(px - x) + (py - y)*(py - y);
            if (d2 < min_d2) min_d2 = d2;
        }
    }
    return sqrtf(min_d2);
}

float cadl_noise_fbm2(float x, float y, int32_t octaves, float lacunarity, float gain, int32_t seed) {
    if (octaves < 1) octaves = 1;
    if (octaves > 12) octaves = 12;
    float sum = 0.0f, amp = 0.5f, freq = 1.0f, norm = 0.0f;
    for (int32_t i = 0; i < octaves; i++) {
        sum += amp * cadl_noise_simplex2(x * freq, y * freq, seed + i * 101);
        norm += amp;
        freq *= lacunarity;
        amp *= gain;
    }
    return norm > 0.0f ? (sum / norm) : 0.0f;
}

float cadl_noise_ridged2(float x, float y, int32_t octaves, float lacunarity, float gain, int32_t seed) {
    if (octaves < 1) octaves = 1;
    if (octaves > 12) octaves = 12;
    float sum = 0.0f, amp = 0.5f, freq = 1.0f, norm = 0.0f;
    for (int32_t i = 0; i < octaves; i++) {
        float n = 1.0f - fabsf(cadl_noise_simplex2(x * freq, y * freq, seed + i * 131));
        sum += amp * n * n;
        norm += amp;
        freq *= lacunarity;
        amp *= gain;
    }
    return norm > 0.0f ? (sum / norm) : 0.0f;
}

float cadl_noise_warp2(float x, float y, float warp_amp, int32_t octaves, int32_t seed) {
    float wx = cadl_noise_fbm2(x + 5.2f, y + 1.3f, octaves, 2.0f, 0.5f, seed + 11);
    float wy = cadl_noise_fbm2(x - 3.7f, y + 8.4f, octaves, 2.0f, 0.5f, seed + 29);
    return cadl_noise_fbm2(x + wx * warp_amp, y + wy * warp_amp, octaves, 2.0f, 0.5f, seed);
}

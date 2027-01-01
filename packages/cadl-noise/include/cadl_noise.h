/* CADL Official Package: cadl-noise
 * Seedable Perlin 2D/3D, Simplex 2D, Worley/Voronoi 2D, fBm, ridged, and domain-warped noise.
 */
#ifndef CADL_NOISE_H
#define CADL_NOISE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

float   cadl_noise_perlin2(float x, float y, int32_t seed);
float   cadl_noise_perlin3(float x, float y, float z, int32_t seed);
float   cadl_noise_simplex2(float x, float y, int32_t seed);
float   cadl_noise_worley2(float x, float y, int32_t seed);
float   cadl_noise_fbm2(float x, float y, int32_t octaves, float lacunarity, float gain, int32_t seed);
float   cadl_noise_ridged2(float x, float y, int32_t octaves, float lacunarity, float gain, int32_t seed);
float   cadl_noise_warp2(float x, float y, float warp_amp, int32_t octaves, int32_t seed);

#ifdef __cplusplus
}
#endif

#ifndef CADL_NOISE_NO_IMPL
#include "../src/cadl_noise_core.c"
#endif

#endif /* CADL_NOISE_H */

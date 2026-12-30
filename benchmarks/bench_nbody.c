#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    const int32_t n = 500;
    const int32_t steps = 120;
    const float dt = 0.01f;
    const float eps = 0.001f;
    float *restrict x = (float *)malloc((size_t)n * sizeof(float));
    float *restrict y = (float *)malloc((size_t)n * sizeof(float));
    float *restrict z = (float *)malloc((size_t)n * sizeof(float));
    float *restrict vx = (float *)malloc((size_t)n * sizeof(float));
    float *restrict vy = (float *)malloc((size_t)n * sizeof(float));
    float *restrict vz = (float *)malloc((size_t)n * sizeof(float));
    for (int32_t i = 0; i < n; i++) {
        float fi = (float)i;
        x[i] = (fi * 0.37f) - 90.0f;
        y[i] = (fi * 0.23f) - 55.0f;
        z[i] = (fi * 0.19f) - 45.0f;
        vx[i] = vy[i] = vz[i] = 0.0f;
    }
    for (int32_t s = 0; s < steps; s++) {
        for (int32_t i = 0; i < n; i++) {
            float xi = x[i], yi = y[i], zi = z[i];
            float ax = 0.0f, ay = 0.0f, az = 0.0f;
            for (int32_t j = 0; j < n; j++) {
                float dx = x[j] - xi;
                float dy = y[j] - yi;
                float dz = z[j] - zi;
                float dist2 = dx * dx + dy * dy + dz * dz + eps;
                float inv = 1.0f / sqrtf(dist2);
                float f = inv * inv * inv;
                ax += dx * f;
                ay += dy * f;
                az += dz * f;
            }
            vx[i] += ax * dt;
            vy[i] += ay * dt;
            vz[i] += az * dt;
        }
        for (int32_t i = 0; i < n; i++) {
            x[i] += vx[i] * dt;
            y[i] += vy[i] * dt;
            z[i] += vz[i] * dt;
        }
    }
    float sum = 0.0f;
    for (int32_t i = 0; i < n; i++) sum += x[i] + y[i] + z[i];
    printf("nbody=%.2f\n", sum);
    free(x); free(y); free(z); free(vx); free(vy); free(vz);
    return 0;
}

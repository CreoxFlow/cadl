#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    const int32_t n = 100000;
    const int32_t frames = 150;
    const float dt = 0.016f;
    const float grav = -9.81f;
    float *restrict x = (float *)malloc((size_t)n * sizeof(float));
    float *restrict y = (float *)malloc((size_t)n * sizeof(float));
    float *restrict vx = (float *)malloc((size_t)n * sizeof(float));
    float *restrict vy = (float *)malloc((size_t)n * sizeof(float));
    for (int32_t i = 0; i < n; i++) {
        float fi = (float)(i % 1000);
        x[i] = fi * 0.1f;
        y[i] = 10.0f + fi * 0.05f;
        vx[i] = 1.5f;
        vy[i] = 3.0f;
    }
    for (int32_t f = 0; f < frames; f++) {
        for (int32_t i = 0; i < n; i++) {
            float lvy = vy[i] + grav * dt;
            float ly = y[i] + lvy * dt;
            if (ly < 0.0f) {
                ly = 0.0f;
                lvy = -lvy * 0.75f;
            }
            x[i] += vx[i] * dt;
            y[i] = ly;
            vy[i] = lvy;
        }
    }
    float acc = 0.0f;
    for (int32_t i = 0; i < n; i++) acc += x[i] + y[i];
    printf("particles=%.1f\n", acc);
    free(x); free(y); free(vx); free(vy);
    return 0;
}

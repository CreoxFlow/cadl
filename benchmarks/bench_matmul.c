#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    const int32_t n = 256;
    const int32_t total = n * n;
    float *a = (float *)malloc((size_t)total * sizeof(float));
    float *b = (float *)malloc((size_t)total * sizeof(float));
    float *c = (float *)calloc((size_t)total, sizeof(float));
    for (int32_t i = 0; i < total; i++) {
        a[i] = (float)((i * 17) % 100) * 0.01f;
        b[i] = (float)((i * 31) % 100) * 0.01f;
    }
    for (int32_t i = 0; i < n; i++) {
        int32_t row = i * n;
        for (int32_t k = 0; k < n; k++) {
            float aik = a[row + k];
            int32_t brow = k * n;
            for (int32_t j = 0; j < n; j++) {
                c[row + j] += aik * b[brow + j];
            }
        }
    }
    float acc = 0.0f;
    for (int32_t i = 0; i < total; i++) acc += c[i];
    printf("matmul=%.1f\n", acc);
    free(a); free(b); free(c);
    return 0;
}

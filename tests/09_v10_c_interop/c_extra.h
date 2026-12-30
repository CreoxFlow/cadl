#ifndef C_EXTRA_H
#define C_EXTRA_H

#include <stdint.h>

#define CE_SCALE 10

typedef struct {
    int32_t a;
    int32_t b;
} CPair;

int32_t c_pair_sum(CPair p);
int32_t c_scale_add(int32_t x, int32_t y);

#endif

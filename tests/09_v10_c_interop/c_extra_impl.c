#include "c_extra.h"

int32_t c_pair_sum(CPair p) {
    return p.a + p.b;
}

int32_t c_scale_add(int32_t x, int32_t y) {
    return (x + y) * CE_SCALE;
}

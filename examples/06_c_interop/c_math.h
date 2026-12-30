#ifndef C_MATH_H
#define C_MATH_H

#include "c_types.h"

#ifdef __cplusplus
extern "C" {
#endif

static inline CVec2 cvec2_add(CVec2 a, CVec2 b) {
    CVec2 r;
    r.x = a.x + b.x;
    r.y = a.y + b.y;
    return r;
}

float cvec2_dot(CVec2 a, CVec2 b);
float cvec2_len(CVec2 v);
Real cbody_area(CBody b);
const char *cbody_describe(CShapeKind kind);
const char *ctag_label(struct CTagInfo info);

void *cbody_heap_new(EntityId id, float x, float y, CShapeKind kind, Real radius);
EntityId cbody_heap_get_id(void *handle);
void cbody_heap_free(void *handle);

#ifdef __cplusplus
}
#endif

#endif

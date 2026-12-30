#include "c_math.h"
#include <math.h>
#include <stdlib.h>

float cvec2_dot(CVec2 a, CVec2 b) {
    return a.x * b.x + a.y * b.y;
}

float cvec2_len(CVec2 v) {
    return sqrtf(v.x * v.x + v.y * v.y);
}

Real cbody_area(CBody b) {
    if (b.kind == CSHAPE_CIRCLE) {
        return C_PI_APPROX * b.radius * b.radius;
    }
    if (b.kind == CSHAPE_BOX) {
        return 4.0 * b.radius * b.radius;
    }
    return 2.0 * C_PI_APPROX * b.radius;
}

const char *cbody_describe(CShapeKind kind) {
    switch (kind) {
        case CSHAPE_CIRCLE: return "circle";
        case CSHAPE_BOX: return "box";
        case CSHAPE_CAPSULE: return "capsule";
        default: return "unknown";
    }
}

const char *ctag_label(struct CTagInfo info) {
    return info.label;
}

void *cbody_heap_new(EntityId id, float x, float y, CShapeKind kind, Real radius) {
    CBody *p = (CBody *)malloc(sizeof(CBody));
    if (!p) return NULL;
    p->id = id;
    p->pos.x = x;
    p->pos.y = y;
    p->kind = kind;
    p->radius = radius;
    return (void *)p;
}

EntityId cbody_heap_get_id(void *handle) {
    if (!handle) return -1;
    return ((CBody *)handle)->id;
}

void cbody_heap_free(void *handle) {
    free(handle);
}

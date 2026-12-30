#ifndef C_TYPES_H
#define C_TYPES_H

#include <stdint.h>

#define C_MAX_UNITS 64
#define C_MAGIC_FLAG 0x10
#define C_GRAVITY 9.81f
#define C_PI_APPROX 3.14159265
#define C_ENGINE_TAG "CADL-C99"
#define C_SQR(x) ((x) * (x))

typedef int32_t EntityId;
typedef double Real;

typedef enum {
    CSHAPE_CIRCLE = 1,
    CSHAPE_BOX = 2,
    CSHAPE_CAPSULE = 3
} CShapeKind;

enum {
    CFLAG_NONE = 0,
    CFLAG_SOLID = 1,
    CFLAG_TRIGGER = 2
};

struct CTagInfo {
    int32_t id;
    const char *label;
};

typedef struct {
    float x, y;
} CVec2;

typedef struct {
    EntityId id;
    CVec2 pos;
    CShapeKind kind;
    Real radius;
} CBody;

#endif

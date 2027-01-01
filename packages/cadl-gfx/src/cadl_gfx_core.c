/*
 * cadl-gfx v1.0.0 — Standalone OpenGL 3.3 Core 3D Engine for CADL v12
 * Features:
 *   - True OpenGL 3.3 Core Profile (VAO / VBO / EBO, zero legacy glBegin/glEnd)
 *   - GLSL 330+ Cook-Torrance GGX PBR + 2048x2048 PCF Shadow Mapping + ACES
 *   - Hardware Instancing (glDrawElementsInstanced + per-instance mat4/color VBO)
 *   - Procedural Atmospheric Sky Dome with fixed back-face culling (GL_CULL_FACE disabled & restored)
 *   - Deterministic Headless Mode for CI, ASan/UBSan/LSan, and automated engine tests
 */

#include "../include/cadl_gfx.h"
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <math.h>
#include <ctype.h>
#ifndef _WIN32
#include <sys/stat.h>
#endif

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* =====================================================================
 * Built-in GLSL 330 Core Shaders
 * ===================================================================== */

static const char *GFX_PBR_VERT_330 =
    "#version 330 core\n"
    "layout(location = 0) in vec3 aPos;\n"
    "layout(location = 1) in vec3 aNormal;\n"
    "layout(location = 2) in vec2 aTexCoord;\n"
    "layout(location = 3) in vec4 aInstCol0;\n"
    "layout(location = 4) in vec4 aInstCol1;\n"
    "layout(location = 5) in vec4 aInstCol2;\n"
    "layout(location = 6) in vec4 aInstCol3;\n"
    "layout(location = 7) in vec3 aInstColor;\n"
    "uniform mat4 uViewProj;\n"
    "uniform mat4 uLightSpace;\n"
    "uniform mat4 uModel;\n"
    "uniform int uUseInstancing;\n"
    "out vec3 vWorldPos;\n"
    "out vec3 vNormal;\n"
    "out vec2 vUV;\n"
    "out vec3 vInstColor;\n"
    "out vec4 vFragPosLightSpace;\n"
    "void main() {\n"
    "    mat4 M = (uUseInstancing != 0) ? mat4(aInstCol0, aInstCol1, aInstCol2, aInstCol3) : uModel;\n"
    "    vec4 wp = M * vec4(aPos, 1.0);\n"
    "    vWorldPos = wp.xyz;\n"
    "    vNormal = normalize(mat3(M) * aNormal);\n"
    "    vUV = aTexCoord;\n"
    "    vInstColor = (uUseInstancing != 0) ? aInstColor : vec3(1.0);\n"
    "    vFragPosLightSpace = uLightSpace * wp;\n"
    "    gl_Position = uViewProj * wp;\n"
    "}\n";

static const char *GFX_PBR_FRAG_330 =
    "#version 330 core\n"
    "in vec3 vWorldPos;\n"
    "in vec3 vNormal;\n"
    "in vec2 vUV;\n"
    "in vec3 vInstColor;\n"
    "in vec4 vFragPosLightSpace;\n"
    "uniform vec3 uCamPos;\n"
    "uniform vec3 uLightDir;\n"
    "uniform vec3 uLightColor;\n"
    "uniform float uLightIntensity;\n"
    "uniform vec3 uAlbedo;\n"
    "uniform float uMetallic;\n"
    "uniform float uRoughness;\n"
    "uniform float uAO;\n"
    "uniform float uEmissive;\n"
    "uniform sampler2D uShadowMap;\n"
    "uniform int uUseShadows;\n"
    "out vec4 FragColor;\n"
    "const float PI = 3.14159265359;\n"
    "float distributionGGX(vec3 N, vec3 H, float r) {\n"
    "    float a = r * r; float a2 = a * a;\n"
    "    float NdotH = max(dot(N, H), 0.0);\n"
    "    float d = (NdotH * NdotH * (a2 - 1.0) + 1.0);\n"
    "    return a2 / max(PI * d * d, 0.0001);\n"
    "}\n"
    "float geometrySchlick(float NdotV, float r) {\n"
    "    float k = ((r + 1.0) * (r + 1.0)) / 8.0;\n"
    "    return NdotV / max(NdotV * (1.0 - k) + k, 0.0001);\n"
    "}\n"
    "float calcShadow(vec4 lsPos, vec3 N, vec3 L) {\n"
    "    if (uUseShadows == 0) return 0.0;\n"
    "    vec3 proj = lsPos.xyz / max(lsPos.w, 0.0001);\n"
    "    proj = proj * 0.5 + 0.5;\n"
    "    if (proj.z > 1.0 || proj.x < 0.0 || proj.x > 1.0 || proj.y < 0.0 || proj.y > 1.0) return 0.0;\n"
    "    float bias = max(0.004 * (1.0 - dot(N, L)), 0.0008);\n"
    "    vec2 texel = 1.0 / vec2(textureSize(uShadowMap, 0));\n"
    "    float shadow = 0.0;\n"
    "    for (int x = -1; x <= 1; x++) {\n"
    "        for (int y = -1; y <= 1; y++) {\n"
    "            float pcf = texture(uShadowMap, proj.xy + vec2(x, y) * texel).r;\n"
    "            shadow += (proj.z - bias > pcf) ? 1.0 : 0.0;\n"
    "        }\n"
    "    }\n"
    "    return shadow / 9.0;\n"
    "}\n"
    "void main() {\n"
    "    vec3 albedo = uAlbedo * vInstColor;\n"
    "    vec3 N = normalize(vNormal);\n"
    "    vec3 V = normalize(uCamPos - vWorldPos);\n"
    "    vec3 L = normalize(-uLightDir);\n"
    "    vec3 H = normalize(V + L);\n"
    "    float rough = clamp(uRoughness, 0.04, 1.0);\n"
    "    vec3 F0 = mix(vec3(0.04), albedo, uMetallic);\n"
    "    float NDF = distributionGGX(N, H, rough);\n"
    "    float G = geometrySchlick(max(dot(N, V), 0.0), rough) * geometrySchlick(max(dot(N, L), 0.0), rough);\n"
    "    vec3 F = F0 + (1.0 - F0) * pow(clamp(1.0 - max(dot(H, V), 0.0), 0.0, 1.0), 5.0);\n"
    "    vec3 spec = (NDF * G * F) / max(4.0 * max(dot(N, V), 0.0) * max(dot(N, L), 0.0), 0.0001);\n"
    "    vec3 kD = (vec3(1.0) - F) * (1.0 - uMetallic);\n"
    "    float NdotL = max(dot(N, L), 0.0);\n"
    "    float shadow = calcShadow(vFragPosLightSpace, N, L);\n"
    "    vec3 Lo = (1.0 - shadow) * (kD * albedo / PI + spec) * (uLightColor * uLightIntensity) * NdotL;\n"
    "    vec3 ambient = vec3(0.16, 0.19, 0.24) * albedo * uAO;\n"
    "    vec3 col = ambient + Lo + albedo * uEmissive;\n"
    "    col = (col * (2.51 * col + 0.03)) / (col * (2.43 * col + 0.59) + 0.14);\n"
    "    col = pow(clamp(col, 0.0, 1.0), vec3(1.0 / 2.2));\n"
    "    FragColor = vec4(col, 1.0);\n"
    "}\n";

static const char *GFX_SHADOW_VERT_330 =
    "#version 330 core\n"
    "layout(location = 0) in vec3 aPos;\n"
    "layout(location = 3) in vec4 aInstCol0;\n"
    "layout(location = 4) in vec4 aInstCol1;\n"
    "layout(location = 5) in vec4 aInstCol2;\n"
    "layout(location = 6) in vec4 aInstCol3;\n"
    "uniform mat4 uLightSpace;\n"
    "uniform mat4 uModel;\n"
    "uniform int uUseInstancing;\n"
    "void main() {\n"
    "    mat4 M = (uUseInstancing != 0) ? mat4(aInstCol0, aInstCol1, aInstCol2, aInstCol3) : uModel;\n"
    "    gl_Position = uLightSpace * M * vec4(aPos, 1.0);\n"
    "}\n";

static const char *GFX_SHADOW_FRAG_330 =
    "#version 330 core\n"
    "void main() {}\n";

static const char *GFX_SKY_VERT_330 =
    "#version 330 core\n"
    "layout(location = 0) in vec3 aPos;\n"
    "uniform mat4 uViewProjNoTrans;\n"
    "out vec3 vDir;\n"
    "void main() {\n"
    "    vDir = aPos;\n"
    "    vec4 p = uViewProjNoTrans * vec4(aPos, 1.0);\n"
    "    gl_Position = p.xyww;\n"
    "}\n";

static const char *GFX_SKY_FRAG_330 =
    "#version 330 core\n"
    "in vec3 vDir;\n"
    "uniform vec3 uZenith;\n"
    "uniform vec3 uHorizon;\n"
    "uniform vec3 uGround;\n"
    "uniform vec3 uSunDir;\n"
    "uniform float uSunIntensity;\n"
    "out vec4 FragColor;\n"
    "void main() {\n"
    "    vec3 d = normalize(vDir);\n"
    "    float h = d.y;\n"
    "    vec3 col = (h >= 0.0)\n"
    "        ? mix(uHorizon, uZenith, pow(clamp(h, 0.0, 1.0), 0.55))\n"
    "        : mix(uHorizon, uGround, clamp(-h * 2.0, 0.0, 1.0));\n"
    "    float sd = max(dot(d, normalize(uSunDir)), 0.0);\n"
    "    col += vec3(1.0, 0.92, 0.78) * (pow(sd, 64.0) * 0.45 + smoothstep(0.996, 0.9995, sd) * 1.4) * uSunIntensity;\n"
    "    FragColor = vec4(col, 1.0);\n"
    "}\n";

/* =====================================================================
 * Minimal Column-Major Mat4 Math (OpenGL 3.3 Core — Zero Legacy Matrix Stack)
 * ===================================================================== */

static void _gfx_m4_ident(float m[16]) {
    memset(m, 0, 16 * sizeof(float));
    m[0] = m[5] = m[10] = m[15] = 1.0f;
}

static void _gfx_m4_mul(float out[16], const float a[16], const float b[16]) {
    float r[16];
    for (int c = 0; c < 4; c++) {
        for (int row = 0; row < 4; row++) {
            r[c * 4 + row] =
                a[0 * 4 + row] * b[c * 4 + 0] +
                a[1 * 4 + row] * b[c * 4 + 1] +
                a[2 * 4 + row] * b[c * 4 + 2] +
                a[3 * 4 + row] * b[c * 4 + 3];
        }
    }
    memcpy(out, r, 16 * sizeof(float));
}

static void _gfx_m4_perspective(float out[16], float fov_deg, float aspect, float zn, float zf) {
    memset(out, 0, 16 * sizeof(float));
    float f = 1.0f / tanf((fov_deg * (float)M_PI / 180.0f) * 0.5f);
    if (aspect < 0.01f) aspect = 1.0f;
    out[0] = f / aspect;
    out[5] = f;
    out[10] = (zf + zn) / (zn - zf);
    out[11] = -1.0f;
    out[14] = (2.0f * zf * zn) / (zn - zf);
}

static void _gfx_m4_ortho(float out[16], float l, float r, float b, float t, float zn, float zf) {
    memset(out, 0, 16 * sizeof(float));
    out[0] = 2.0f / (r - l);
    out[5] = 2.0f / (t - b);
    out[10] = -2.0f / (zf - zn);
    out[12] = -(r + l) / (r - l);
    out[13] = -(t + b) / (t - b);
    out[14] = -(zf + zn) / (zf - zn);
    out[15] = 1.0f;
}

static void _gfx_m4_look_at(float out[16], float ex, float ey, float ez, float tx, float ty, float tz) {
    float fx = tx - ex, fy = ty - ey, fz = tz - ez;
    float fl = sqrtf(fx * fx + fy * fy + fz * fz);
    if (fl < 1e-6f) { fx = 0.0f; fy = 0.0f; fz = -1.0f; fl = 1.0f; }
    fx /= fl; fy /= fl; fz /= fl;

    float ux = 0.0f, uy = 1.0f, uz = 0.0f;
    if (fabsf(fy) > 0.99f) { ux = 0.0f; uy = 0.0f; uz = 1.0f; }

    float sx = fy * uz - fz * uy;
    float sy = fz * ux - fx * uz;
    float sz = fx * uy - fy * ux;
    float sl = sqrtf(sx * sx + sy * sy + sz * sz);
    if (sl < 1e-6f) sl = 1.0f;
    sx /= sl; sy /= sl; sz /= sl;

    float rux = sy * fz - sz * fy;
    float ruy = sz * fx - sx * fz;
    float ruz = sx * fy - sy * fx;

    _gfx_m4_ident(out);
    out[0] = sx;  out[4] = sy;  out[8]  = sz;  out[12] = -(sx * ex + sy * ey + sz * ez);
    out[1] = rux; out[5] = ruy; out[9]  = ruz; out[13] = -(rux * ex + ruy * ey + ruz * ez);
    out[2] = -fx; out[6] = -fy; out[10] = -fz; out[14] =  (fx * ex + fy * ey + fz * ez);
}

static void _gfx_m4_trs(float out[16], float px, float py, float pz, float rot_y, float sx, float sy, float sz) {
    float c = cosf(rot_y), s = sinf(rot_y);
    _gfx_m4_ident(out);
    out[0] =  c * sx; out[1] = 0.0f; out[2]  = -s * sx;
    out[4] =  0.0f;   out[5] = sy;   out[6]  =  0.0f;
    out[8] =  s * sz; out[9] = 0.0f; out[10] =  c * sz;
    out[12] = px;     out[13] = py;  out[14] =  pz;
}

/* =====================================================================
 * Optional Win32 OpenGL 3.3 Core Profile Backend (Zero Fixed-Function)
 * ===================================================================== */

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <GL/gl.h>

typedef ptrdiff_t GLsizeiptr;
typedef char GLchar;

#define GL_ARRAY_BUFFER              0x8892
#define GL_ELEMENT_ARRAY_BUFFER      0x8893
#define GL_STATIC_DRAW               0x88E4
#define GL_DYNAMIC_DRAW              0x88E8
#define GL_FRAGMENT_SHADER           0x8B30
#define GL_VERTEX_SHADER             0x8B31
#define GL_COMPILE_STATUS            0x8B81
#define GL_LINK_STATUS               0x8B82
#define GL_FRAMEBUFFER               0x8D40
#define GL_DEPTH_ATTACHMENT          0x8D00
#define GL_DEPTH_COMPONENT24         0x81A6
#define GL_CLAMP_TO_BORDER           0x812D
#define GL_TEXTURE0                  0x84C0
#define GL_TEXTURE1                  0x84C1

#define WGL_CONTEXT_MAJOR_VERSION_ARB    0x2091
#define WGL_CONTEXT_MINOR_VERSION_ARB    0x2092
#define WGL_CONTEXT_PROFILE_MASK_ARB     0x9126
#define WGL_CONTEXT_CORE_PROFILE_BIT_ARB 0x00000001

typedef HGLRC (WINAPI *PFNWGLCREATECONTEXTATTRIBSARBPROC)(HDC, HGLRC, const int *);
typedef void (APIENTRY *PFNGLGENVERTEXARRAYSPROC)(GLsizei, GLuint *);
typedef void (APIENTRY *PFNGLBINDVERTEXARRAYPROC)(GLuint);
typedef void (APIENTRY *PFNGLDELETEVERTEXARRAYSPROC)(GLsizei, const GLuint *);
typedef void (APIENTRY *PFNGLGENBUFFERSPROC)(GLsizei, GLuint *);
typedef void (APIENTRY *PFNGLBINDBUFFERPROC)(GLenum, GLuint);
typedef void (APIENTRY *PFNGLBUFFERDATAPROC)(GLenum, GLsizeiptr, const void *, GLenum);
typedef void (APIENTRY *PFNGLDELETEBUFFERSPROC)(GLsizei, const GLuint *);
typedef void (APIENTRY *PFNGLVERTEXATTRIBPOINTERPROC)(GLuint, GLint, GLenum, GLboolean, GLsizei, const void *);
typedef void (APIENTRY *PFNGLENABLEVERTEXATTRIBARRAYPROC)(GLuint);
typedef void (APIENTRY *PFNGLVERTEXATTRIBDIVISORPROC)(GLuint, GLuint);
typedef void (APIENTRY *PFNGLDRAWELEMENTSINSTANCEDPROC)(GLenum, GLsizei, GLenum, const void *, GLsizei);
typedef GLuint (APIENTRY *PFNGLCREATESHADERPROC)(GLenum);
typedef void (APIENTRY *PFNGLSHADERSOURCEPROC)(GLuint, GLsizei, const GLchar *const *, const GLint *);
typedef void (APIENTRY *PFNGLCOMPILESHADERPROC)(GLuint);
typedef void (APIENTRY *PFNGLGETSHADERIVPROC)(GLuint, GLenum, GLint *);
typedef void (APIENTRY *PFNGLDELETESHADERPROC)(GLuint);
typedef GLuint (APIENTRY *PFNGLCREATEPROGRAMPROC)(void);
typedef void (APIENTRY *PFNGLATTACHSHADERPROC)(GLuint, GLuint);
typedef void (APIENTRY *PFNGLLINKPROGRAMPROC)(GLuint);
typedef void (APIENTRY *PFNGLGETPROGRAMIVPROC)(GLuint, GLenum, GLint *);
typedef void (APIENTRY *PFNGLUSEPROGRAMPROC)(GLuint);
typedef void (APIENTRY *PFNGLDELETEPROGRAMPROC)(GLuint);
typedef GLint (APIENTRY *PFNGLGETUNIFORMLOCATIONPROC)(GLuint, const GLchar *);
typedef void (APIENTRY *PFNGLUNIFORMMATRIX4FVPROC)(GLint, GLsizei, GLboolean, const GLfloat *);
typedef void (APIENTRY *PFNGLUNIFORM3FPROC)(GLint, GLfloat, GLfloat, GLfloat);
typedef void (APIENTRY *PFNGLUNIFORM1FPROC)(GLint, GLfloat);
typedef void (APIENTRY *PFNGLUNIFORM1IPROC)(GLint, GLint);
typedef void (APIENTRY *PFNGLGENFRAMEBUFFERSPROC)(GLsizei, GLuint *);
typedef void (APIENTRY *PFNGLBINDFRAMEBUFFERPROC)(GLenum, GLuint);
typedef void (APIENTRY *PFNGLFRAMEBUFFERTEXTURE2DPROC)(GLenum, GLenum, GLenum, GLuint, GLint);
typedef void (APIENTRY *PFNGLDELETEFRAMEBUFFERSPROC)(GLsizei, const GLuint *);
typedef void (APIENTRY *PFNGLACTIVETEXTUREPROC)(GLenum);
typedef void (APIENTRY *PFNGLDISABLEVERTEXATTRIBARRAYPROC)(GLuint);
typedef void (APIENTRY *PFNGLGETSHADERINFOLOGPROC)(GLuint, GLsizei, GLsizei *, GLchar *);
typedef void (APIENTRY *PFNGLGETPROGRAMINFOLOGPROC)(GLuint, GLsizei, GLsizei *, GLchar *);

static PFNGLGENVERTEXARRAYSPROC       _glGenVertexArrays = NULL;
static PFNGLBINDVERTEXARRAYPROC       _glBindVertexArray = NULL;
static PFNGLDELETEVERTEXARRAYSPROC    _glDeleteVertexArrays = NULL;
static PFNGLGENBUFFERSPROC            _glGenBuffers = NULL;
static PFNGLBINDBUFFERPROC            _glBindBuffer = NULL;
static PFNGLBUFFERDATAPROC            _glBufferData = NULL;
static PFNGLDELETEBUFFERSPROC         _glDeleteBuffers = NULL;
static PFNGLVERTEXATTRIBPOINTERPROC   _glVertexAttribPointer = NULL;
static PFNGLENABLEVERTEXATTRIBARRAYPROC _glEnableVertexAttribArray = NULL;
static PFNGLVERTEXATTRIBDIVISORPROC   _glVertexAttribDivisor = NULL;
static PFNGLDRAWELEMENTSINSTANCEDPROC _glDrawElementsInstanced = NULL;
static PFNGLCREATESHADERPROC          _glCreateShader = NULL;
static PFNGLSHADERSOURCEPROC          _glShaderSource = NULL;
static PFNGLCOMPILESHADERPROC         _glCompileShader = NULL;
static PFNGLGETSHADERIVPROC           _glGetShaderiv = NULL;
static PFNGLDELETESHADERPROC          _glDeleteShader = NULL;
static PFNGLCREATEPROGRAMPROC         _glCreateProgram = NULL;
static PFNGLATTACHSHADERPROC          _glAttachShader = NULL;
static PFNGLLINKPROGRAMPROC           _glLinkProgram = NULL;
static PFNGLGETPROGRAMIVPROC          _glGetProgramiv = NULL;
static PFNGLUSEPROGRAMPROC            _glUseProgram = NULL;
static PFNGLDELETEPROGRAMPROC         _glDeleteProgram = NULL;
static PFNGLGETUNIFORMLOCATIONPROC    _glGetUniformLocation = NULL;
static PFNGLUNIFORMMATRIX4FVPROC      _glUniformMatrix4fv = NULL;
static PFNGLUNIFORM3FPROC             _glUniform3f = NULL;
static PFNGLUNIFORM1FPROC             _glUniform1f = NULL;
static PFNGLUNIFORM1IPROC             _glUniform1i = NULL;
static PFNGLGENFRAMEBUFFERSPROC       _glGenFramebuffers = NULL;
static PFNGLBINDFRAMEBUFFERPROC       _glBindFramebuffer = NULL;
static PFNGLFRAMEBUFFERTEXTURE2DPROC  _glFramebufferTexture2D = NULL;
static PFNGLDELETEFRAMEBUFFERSPROC    _glDeleteFramebuffers = NULL;
static PFNGLACTIVETEXTUREPROC         _glActiveTexture = NULL;
static PFNGLDISABLEVERTEXATTRIBARRAYPROC _glDisableVertexAttribArray = NULL;
static PFNGLGETSHADERINFOLOGPROC      _glGetShaderInfoLog = NULL;
static PFNGLGETPROGRAMINFOLOGPROC     _glGetProgramInfoLog = NULL;

static HWND  _gfx_hwnd = NULL;
static HDC   _gfx_hdc = NULL;
static HGLRC _gfx_hglrc = NULL;

static void *_gfx_get_proc(const char *name) {
    PROC p = wglGetProcAddress(name);
    uintptr_t v = (uintptr_t)p;
    if (v > 3 && p != (PROC)(intptr_t)-1) {
        return (void *)p;
    }
    HMODULE gl_mod = GetModuleHandleA("opengl32.dll");
    if (gl_mod) {
        FARPROC fp = GetProcAddress(gl_mod, name);
        if (fp) return (void *)fp;
    }
    return NULL;
}

static void *_gfx_get_proc_fb(const char *name, const char *fallback) {
    void *p = _gfx_get_proc(name);
    if (!p && fallback) p = _gfx_get_proc(fallback);
    return p;
}

static bool _gfx_load_gl33_procs(void) {
    _glGenVertexArrays          = (PFNGLGENVERTEXARRAYSPROC)_gfx_get_proc("glGenVertexArrays");
    _glBindVertexArray          = (PFNGLBINDVERTEXARRAYPROC)_gfx_get_proc("glBindVertexArray");
    _glDeleteVertexArrays       = (PFNGLDELETEVERTEXARRAYSPROC)_gfx_get_proc("glDeleteVertexArrays");
    _glGenBuffers               = (PFNGLGENBUFFERSPROC)_gfx_get_proc("glGenBuffers");
    _glBindBuffer               = (PFNGLBINDBUFFERPROC)_gfx_get_proc("glBindBuffer");
    _glBufferData               = (PFNGLBUFFERDATAPROC)_gfx_get_proc("glBufferData");
    _glDeleteBuffers            = (PFNGLDELETEBUFFERSPROC)_gfx_get_proc("glDeleteBuffers");
    _glVertexAttribPointer      = (PFNGLVERTEXATTRIBPOINTERPROC)_gfx_get_proc("glVertexAttribPointer");
    _glEnableVertexAttribArray  = (PFNGLENABLEVERTEXATTRIBARRAYPROC)_gfx_get_proc("glEnableVertexAttribArray");
    _glDisableVertexAttribArray = (PFNGLDISABLEVERTEXATTRIBARRAYPROC)_gfx_get_proc("glDisableVertexAttribArray");
    _glVertexAttribDivisor      = (PFNGLVERTEXATTRIBDIVISORPROC)_gfx_get_proc_fb("glVertexAttribDivisor", "glVertexAttribDivisorARB");
    _glDrawElementsInstanced    = (PFNGLDRAWELEMENTSINSTANCEDPROC)_gfx_get_proc_fb("glDrawElementsInstanced", "glDrawElementsInstancedARB");
    _glCreateShader             = (PFNGLCREATESHADERPROC)_gfx_get_proc("glCreateShader");
    _glShaderSource             = (PFNGLSHADERSOURCEPROC)_gfx_get_proc("glShaderSource");
    _glCompileShader            = (PFNGLCOMPILESHADERPROC)_gfx_get_proc("glCompileShader");
    _glGetShaderiv              = (PFNGLGETSHADERIVPROC)_gfx_get_proc("glGetShaderiv");
    _glGetShaderInfoLog         = (PFNGLGETSHADERINFOLOGPROC)_gfx_get_proc("glGetShaderInfoLog");
    _glDeleteShader             = (PFNGLDELETESHADERPROC)_gfx_get_proc("glDeleteShader");
    _glCreateProgram            = (PFNGLCREATEPROGRAMPROC)_gfx_get_proc("glCreateProgram");
    _glAttachShader             = (PFNGLATTACHSHADERPROC)_gfx_get_proc("glAttachShader");
    _glLinkProgram              = (PFNGLLINKPROGRAMPROC)_gfx_get_proc("glLinkProgram");
    _glGetProgramiv             = (PFNGLGETPROGRAMIVPROC)_gfx_get_proc("glGetProgramiv");
    _glGetProgramInfoLog        = (PFNGLGETPROGRAMINFOLOGPROC)_gfx_get_proc("glGetProgramInfoLog");
    _glUseProgram               = (PFNGLUSEPROGRAMPROC)_gfx_get_proc("glUseProgram");
    _glDeleteProgram            = (PFNGLDELETEPROGRAMPROC)_gfx_get_proc("glDeleteProgram");
    _glGetUniformLocation       = (PFNGLGETUNIFORMLOCATIONPROC)_gfx_get_proc("glGetUniformLocation");
    _glUniformMatrix4fv         = (PFNGLUNIFORMMATRIX4FVPROC)_gfx_get_proc("glUniformMatrix4fv");
    _glUniform3f                = (PFNGLUNIFORM3FPROC)_gfx_get_proc("glUniform3f");
    _glUniform1f                = (PFNGLUNIFORM1FPROC)_gfx_get_proc("glUniform1f");
    _glUniform1i                = (PFNGLUNIFORM1IPROC)_gfx_get_proc("glUniform1i");
    _glGenFramebuffers          = (PFNGLGENFRAMEBUFFERSPROC)_gfx_get_proc("glGenFramebuffers");
    _glBindFramebuffer          = (PFNGLBINDFRAMEBUFFERPROC)_gfx_get_proc("glBindFramebuffer");
    _glFramebufferTexture2D     = (PFNGLFRAMEBUFFERTEXTURE2DPROC)_gfx_get_proc("glFramebufferTexture2D");
    _glDeleteFramebuffers       = (PFNGLDELETEFRAMEBUFFERSPROC)_gfx_get_proc("glDeleteFramebuffers");
    _glActiveTexture            = (PFNGLACTIVETEXTUREPROC)_gfx_get_proc_fb("glActiveTexture", "glActiveTextureARB");

    bool ok = _glGenVertexArrays && _glBindVertexArray && _glDeleteVertexArrays &&
              _glGenBuffers && _glBindBuffer && _glBufferData && _glDeleteBuffers &&
              _glVertexAttribPointer && _glEnableVertexAttribArray && _glDisableVertexAttribArray &&
              _glVertexAttribDivisor && _glDrawElementsInstanced &&
              _glCreateShader && _glShaderSource && _glCompileShader && _glGetShaderiv && _glDeleteShader &&
              _glCreateProgram && _glAttachShader && _glLinkProgram && _glGetProgramiv && _glUseProgram && _glDeleteProgram &&
              _glGetUniformLocation && _glUniformMatrix4fv && _glUniform3f && _glUniform1f && _glUniform1i &&
              _glGenFramebuffers && _glBindFramebuffer && _glFramebufferTexture2D && _glDeleteFramebuffers &&
              _glActiveTexture;
    if (!ok) {
        fprintf(stderr, "[cadl-gfx] Warning: OpenGL 3.3 Core entry points unavailable on this driver; falling back to headless mode.\n");
    }
    return ok;
}
#endif

/* =====================================================================
 * Engine State (VAO/VBO/EBO Registry, Shaders, Shadow FBO, Instancing)
 * ===================================================================== */

typedef struct {
    bool active;
    uint32_t vao;
    uint32_t vbo;
    uint32_t ebo;
    int32_t vertex_count;
    int32_t index_count;
    float *cpu_verts;      /* 8 floats/vert: px,py,pz,nx,ny,nz,u,v */
    uint32_t *cpu_indices;
} GfxMeshSlot;

typedef struct {
    bool active;
    uint32_t program;
    bool file_backed;
    char vert_path[512];
    char frag_path[512];
    int64_t vert_mtime;
    int64_t vert_size;
    int64_t frag_mtime;
    int64_t frag_size;
    uint64_t content_hash;
    int32_t reload_count;
    int32_t error_count;
    char last_error[512];
} GfxShaderSlot;

typedef struct {
    float model[16];
    float color[3];
} GfxInstanceGPU;

static bool _gfx_initialized = false;
static bool _gfx_headless = true;
static bool _gfx_open = false;
static int32_t _gfx_w = 1280;
static int32_t _gfx_h = 720;

static GfxMeshSlot _gfx_meshes[GFX_MAX_MESHES];
static GfxShaderSlot _gfx_shaders[GFX_MAX_SHADERS];

static int32_t _gfx_sh_pbr = -1;
static int32_t _gfx_sh_pbr_override = -1;
static int32_t _gfx_sh_sky_override = -1;
static float _gfx_env_time = 0.0f;
static float _gfx_env_wind = 0.35f;
static float _gfx_env_day_hour = 12.0f;
static float _gfx_fog_r = 0.62f, _gfx_fog_g = 0.78f, _gfx_fog_b = 0.94f;
static int32_t _gfx_sh_shadow = -1;
static int32_t _gfx_sh_sky = -1;
static int32_t _gfx_sky_mesh = -1;

static uint32_t _gfx_shadow_fbo = 0;
static uint32_t _gfx_shadow_tex = 0;
static uint32_t _gfx_inst_vbo = 0;
static bool _gfx_in_shadow_pass = false;

static GfxCamera _gfx_cam;
static GfxDirLight _gfx_light;
static float _gfx_view[16];
static float _gfx_proj[16];
static float _gfx_view_proj[16];
static float _gfx_light_space[16];

static int32_t _gfx_batch_mesh = -1;
static GfxInstanceGPU *_gfx_batch_buf = NULL;
static int32_t _gfx_batch_count = 0;
static int32_t _gfx_batch_cap = 0;

static GfxStats _gfx_stats;

static void _gfx_recompute_matrices(void) {
    float aspect = (_gfx_h > 0) ? ((float)_gfx_w / (float)_gfx_h) : 1.7777f;
    _gfx_m4_look_at(_gfx_view, _gfx_cam.eye_x, _gfx_cam.eye_y, _gfx_cam.eye_z,
                    _gfx_cam.target_x, _gfx_cam.target_y, _gfx_cam.target_z);
    _gfx_m4_perspective(_gfx_proj, _gfx_cam.fov_deg > 1.0f ? _gfx_cam.fov_deg : 60.0f,
                        aspect, _gfx_cam.near_plane > 0.001f ? _gfx_cam.near_plane : 0.1f,
                        _gfx_cam.far_plane > 1.0f ? _gfx_cam.far_plane : 500.0f);
    _gfx_m4_mul(_gfx_view_proj, _gfx_proj, _gfx_view);

    float lview[16], lproj[16];
    float lx = -_gfx_light.dir_x * 40.0f;
    float ly = -_gfx_light.dir_y * 40.0f;
    float lz = -_gfx_light.dir_z * 40.0f;
    _gfx_m4_look_at(lview, lx, ly, lz, 0.0f, 0.0f, 0.0f);
    _gfx_m4_ortho(lproj, -35.0f, 35.0f, -35.0f, 35.0f, 1.0f, 120.0f);
    _gfx_m4_mul(_gfx_light_space, lproj, lview);
}

static bool _gfx_keys[256] = {0};
static bool _gfx_mouse_locked = false;
static bool _gfx_cursor_hidden = false;
static float _gfx_mouse_dx = 0.0f;
static float _gfx_mouse_dy = 0.0f;

#ifdef _WIN32
static LRESULT CALLBACK _gfx_wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_CLOSE || msg == WM_DESTROY) {
        _gfx_open = false;
        PostQuitMessage(0);
        return 0;
    }
    if (msg == WM_SIZE) {
        int nw = (int)LOWORD(lp);
        int nh = (int)HIWORD(lp);
        if (nw > 0 && nh > 0) {
            _gfx_w = nw;
            _gfx_h = nh;
        }
        return 0;
    }
    if (msg == WM_KILLFOCUS) {
        memset(_gfx_keys, 0, sizeof(_gfx_keys));
        if (_gfx_cursor_hidden) {
            ShowCursor(TRUE);
            _gfx_cursor_hidden = false;
        }
        _gfx_mouse_locked = false;
        return 0;
    }
    if (msg == WM_LBUTTONDOWN) {
        if (!_gfx_mouse_locked && !_gfx_headless && _gfx_hwnd) {
            gfx_set_mouse_locked(true);
        }
        return 0;
    }
    if (msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN) {
        if (wp < 256) _gfx_keys[wp] = true;
        if (wp == VK_ESCAPE) {
            _gfx_open = false;
            PostQuitMessage(0);
            return 0;
        }
        return 0;
    }
    if (msg == WM_KEYUP || msg == WM_SYSKEYUP) {
        if (wp < 256) _gfx_keys[wp] = false;
        return 0;
    }
    return DefWindowProcA(hwnd, msg, wp, lp);
}
#endif

/* =====================================================================
 * GLSL 330+ Validation & Shader Compilation
 * ===================================================================== */

static bool _gfx_validate_glsl330_strict(const char *src, char *err_buf, size_t err_cap) {
    if (!src || !*src) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "empty shader source");
        return false;
    }
    const char *p = strstr(src, "#version");
    if (!p) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "missing #version 330 directive");
        return false;
    }
    p += 8;
    while (*p && isspace((unsigned char)*p)) p++;
    int ver = atoi(p);
    if (ver < 330) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "GLSL version %d < 330", ver);
        return false;
    }
    if (!strstr(src, "main")) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "missing main() entry point");
        return false;
    }
    /* Check balanced braces and block comments */
    int depth = 0;
    bool in_line_c = false, in_blk_c = false;
    for (const char *q = src; *q; q++) {
        if (in_line_c) {
            if (*q == '\n') in_line_c = false;
            continue;
        }
        if (in_blk_c) {
            if (q[0] == '*' && q[1] == '/') { in_blk_c = false; q++; }
            continue;
        }
        if (q[0] == '/' && q[1] == '/') { in_line_c = true; q++; continue; }
        if (q[0] == '/' && q[1] == '*') { in_blk_c = true; q++; continue; }
        if (*q == '{') depth++;
        else if (*q == '}') {
            depth--;
            if (depth < 0) {
                if (err_buf && err_cap) snprintf(err_buf, err_cap, "unmatched '}' in GLSL source");
                return false;
            }
        }
    }
    if (in_blk_c) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "unclosed /* comment in GLSL source");
        return false;
    }
    if (depth != 0) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "unbalanced '{' / '}' in GLSL source");
        return false;
    }
    return true;
}

bool gfx_validate_glsl330(const char *src) {
    return _gfx_validate_glsl330_strict(src, NULL, 0);
}

static uint64_t _gfx_fnv1a(const char *a, const char *b) {
    uint64_t h = 1469598103934665603ULL;
    if (a) {
        for (const unsigned char *p = (const unsigned char *)a; *p; p++) {
            h ^= (uint64_t)(*p);
            h *= 1099511628211ULL;
        }
    }
    h ^= 0xFFu;
    h *= 1099511628211ULL;
    if (b) {
        for (const unsigned char *p = (const unsigned char *)b; *p; p++) {
            h ^= (uint64_t)(*p);
            h *= 1099511628211ULL;
        }
    }
    return h;
}

static bool _gfx_file_stat(const char *path, int64_t *out_mtime, int64_t *out_size) {
    if (!path || !*path) return false;
#ifdef _WIN32
    WIN32_FILE_ATTRIBUTE_DATA fad;
    if (!GetFileAttributesExA(path, GetFileExInfoStandard, &fad)) return false;
    uint64_t mt = ((uint64_t)fad.ftLastWriteTime.dwHighDateTime << 32) | (uint64_t)fad.ftLastWriteTime.dwLowDateTime;
    uint64_t sz = ((uint64_t)fad.nFileSizeHigh << 32) | (uint64_t)fad.nFileSizeLow;
    *out_mtime = (int64_t)mt;
    *out_size = (int64_t)sz;
    return true;
#else
    struct stat st;
    if (stat(path, &st) != 0) return false;
    *out_mtime = (int64_t)st.st_mtime;
    *out_size = (int64_t)st.st_size;
    return true;
#endif
}

static char *_gfx_read_file_text(const char *path) {
    if (!path || !*path) return NULL;
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long sz = ftell(f);
    if (sz < 0) { fclose(f); return NULL; }
    fseek(f, 0, SEEK_SET);
    char *buf = (char *)malloc((size_t)sz + 1u);
    if (!buf) { fclose(f); return NULL; }
    size_t n = fread(buf, 1, (size_t)sz, f);
    buf[n] = '\0';
    fclose(f);
    return buf;
}

static bool _gfx_compile_program_checked(const char *vert_src, const char *frag_src, uint32_t *out_prog, char *err_buf, size_t err_cap) {
    if (err_buf && err_cap) err_buf[0] = '\0';
    char sub_err[256] = {0};
    if (!_gfx_validate_glsl330_strict(vert_src, sub_err, sizeof(sub_err))) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "vertex shader: %s", sub_err);
        return false;
    }
    if (!_gfx_validate_glsl330_strict(frag_src, sub_err, sizeof(sub_err))) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "fragment shader: %s", sub_err);
        return false;
    }
    uint32_t prog = 0;
#ifdef _WIN32
    if (!_gfx_headless && _glCreateShader && _glCreateProgram) {
        GLuint vs = _glCreateShader(GL_VERTEX_SHADER);
        _glShaderSource(vs, 1, &vert_src, NULL);
        _glCompileShader(vs);
        GLint ok = 0;
        _glGetShaderiv(vs, GL_COMPILE_STATUS, &ok);
        if (!ok) {
            char log[440] = {0};
            if (_glGetShaderInfoLog) _glGetShaderInfoLog(vs, sizeof(log) - 1, NULL, log);
            if (err_buf && err_cap) snprintf(err_buf, err_cap, "vertex compile: %s", log[0] ? log : "failed");
            _glDeleteShader(vs);
            return false;
        }
        GLuint fs = _glCreateShader(GL_FRAGMENT_SHADER);
        _glShaderSource(fs, 1, &frag_src, NULL);
        _glCompileShader(fs);
        _glGetShaderiv(fs, GL_COMPILE_STATUS, &ok);
        if (!ok) {
            char log[440] = {0};
            if (_glGetShaderInfoLog) _glGetShaderInfoLog(fs, sizeof(log) - 1, NULL, log);
            if (err_buf && err_cap) snprintf(err_buf, err_cap, "fragment compile: %s", log[0] ? log : "failed");
            _glDeleteShader(vs);
            _glDeleteShader(fs);
            return false;
        }
        GLuint p = _glCreateProgram();
        _glAttachShader(p, vs);
        _glAttachShader(p, fs);
        _glLinkProgram(p);
        _glDeleteShader(vs);
        _glDeleteShader(fs);
        _glGetProgramiv(p, GL_LINK_STATUS, &ok);
        if (!ok) {
            char log[440] = {0};
            if (_glGetProgramInfoLog) _glGetProgramInfoLog(p, sizeof(log) - 1, NULL, log);
            if (err_buf && err_cap) snprintf(err_buf, err_cap, "program link: %s", log[0] ? log : "failed");
            _glDeleteProgram(p);
            return false;
        }
        prog = (uint32_t)p;
    }
#endif
    *out_prog = prog;
    return true;
}

int32_t gfx_compile_shader(const char *vert_src, const char *frag_src) {
    if (!_gfx_initialized) return -1;
    int32_t slot = -1;
    for (int32_t i = 0; i < GFX_MAX_SHADERS; i++) {
        if (!_gfx_shaders[i].active) { slot = i; break; }
    }
    if (slot < 0) return -1;

    uint32_t prog = 0;
    char err[512] = {0};
    if (!_gfx_compile_program_checked(vert_src, frag_src, &prog, err, sizeof(err))) {
        if (err[0]) fprintf(stderr, "[cadl-gfx] Shader compile error: %s\n", err);
        return -1;
    }

    memset(&_gfx_shaders[slot], 0, sizeof(GfxShaderSlot));
    _gfx_shaders[slot].active = true;
    _gfx_shaders[slot].program = prog;
    _gfx_shaders[slot].content_hash = _gfx_fnv1a(vert_src, frag_src);
    _gfx_stats.active_shaders++;
    return slot;
}

int32_t gfx_load_shader_files(const char *vert_path, const char *frag_path) {
    if (!_gfx_initialized || !vert_path || !frag_path) return -1;
    int64_t vm = 0, vs = 0, fm = 0, fs = 0;
    if (!_gfx_file_stat(vert_path, &vm, &vs) || !_gfx_file_stat(frag_path, &fm, &fs)) {
        fprintf(stderr, "[cadl-gfx] Cannot stat shader files: %s / %s\n", vert_path, frag_path);
        return -1;
    }
    char *vsrc = _gfx_read_file_text(vert_path);
    char *fsrc = _gfx_read_file_text(frag_path);
    if (!vsrc || !fsrc) {
        free(vsrc); free(fsrc);
        return -1;
    }
    int32_t slot = gfx_compile_shader(vsrc, fsrc);
    if (slot >= 0) {
        GfxShaderSlot *sh = &_gfx_shaders[slot];
        sh->file_backed = true;
        snprintf(sh->vert_path, sizeof(sh->vert_path), "%s", vert_path);
        snprintf(sh->frag_path, sizeof(sh->frag_path), "%s", frag_path);
        sh->vert_mtime = vm; sh->vert_size = vs;
        sh->frag_mtime = fm; sh->frag_size = fs;
        sh->content_hash = _gfx_fnv1a(vsrc, fsrc);
        sh->reload_count = 0;
        sh->error_count = 0;
        sh->last_error[0] = '\0';
    }
    free(vsrc);
    free(fsrc);
    return slot;
}

int32_t gfx_hot_reload_shader(int32_t handle) {
    if (!_gfx_initialized || handle < 0 || handle >= GFX_MAX_SHADERS) return 0;
    GfxShaderSlot *sh = &_gfx_shaders[handle];
    if (!sh->active || !sh->file_backed) return 0;

    int64_t vm = 0, vs = 0, fm = 0, fs = 0;
    if (!_gfx_file_stat(sh->vert_path, &vm, &vs) || !_gfx_file_stat(sh->frag_path, &fm, &fs)) {
        return 0;
    }
    bool meta_changed = (vm != sh->vert_mtime || vs != sh->vert_size ||
                         fm != sh->frag_mtime || fs != sh->frag_size);
    char *vsrc = _gfx_read_file_text(sh->vert_path);
    char *fsrc = _gfx_read_file_text(sh->frag_path);
    if (!vsrc || !fsrc) {
        free(vsrc); free(fsrc);
        return 0;
    }
    uint64_t new_hash = _gfx_fnv1a(vsrc, fsrc);
    if (!meta_changed && new_hash == sh->content_hash) {
        free(vsrc); free(fsrc);
        return 0;
    }
    if (new_hash == sh->content_hash) {
        sh->vert_mtime = vm; sh->vert_size = vs;
        sh->frag_mtime = fm; sh->frag_size = fs;
        free(vsrc); free(fsrc);
        return 0;
    }

    uint32_t new_prog = 0;
    char err[512] = {0};
    bool ok = _gfx_compile_program_checked(vsrc, fsrc, &new_prog, err, sizeof(err));
    free(vsrc);
    free(fsrc);

    sh->vert_mtime = vm; sh->vert_size = vs;
    sh->frag_mtime = fm; sh->frag_size = fs;
    sh->content_hash = new_hash;

    if (!ok) {
        /* SAFE FALLBACK: keep previous working sh->program untouched! */
        sh->error_count++;
        snprintf(sh->last_error, sizeof(sh->last_error), "%s", err[0] ? err : "shader compile error");
        fprintf(stderr, "[cadl-gfx hot] Shader #%d compile failed (keeping previous working shader): %s\n",
                handle, sh->last_error);
        fflush(stderr);
        return -1;
    }

#ifdef _WIN32
    if (!_gfx_headless && sh->program && _glDeleteProgram) {
        _glDeleteProgram(sh->program);
    }
#endif
    sh->program = new_prog;
    sh->reload_count++;
    sh->last_error[0] = '\0';
    return 1;
}

int32_t gfx_hot_reload_all_shaders(void) {
    if (!_gfx_initialized) return 0;
    int32_t reloaded = 0;
    for (int32_t i = 0; i < GFX_MAX_SHADERS; i++) {
        if (_gfx_shaders[i].active && _gfx_shaders[i].file_backed) {
            if (gfx_hot_reload_shader(i) == 1) reloaded++;
        }
    }
    return reloaded;
}

int32_t gfx_shader_reload_count(int32_t handle) {
    if (handle < 0 || handle >= GFX_MAX_SHADERS || !_gfx_shaders[handle].active) return 0;
    return _gfx_shaders[handle].reload_count;
}

int32_t gfx_shader_error_count(int32_t handle) {
    if (handle < 0 || handle >= GFX_MAX_SHADERS || !_gfx_shaders[handle].active) return 0;
    return _gfx_shaders[handle].error_count;
}

const char *gfx_shader_last_error(int32_t handle) {
    if (handle < 0 || handle >= GFX_MAX_SHADERS || !_gfx_shaders[handle].active) return "";
    return _gfx_shaders[handle].last_error;
}

bool gfx_use_pbr_shader(int32_t handle) {
    if (handle < 0) {
        _gfx_sh_pbr_override = -1;
        return true;
    }
    if (handle >= GFX_MAX_SHADERS || !_gfx_shaders[handle].active) return false;
    _gfx_sh_pbr_override = handle;
    return true;
}

bool gfx_use_sky_shader(int32_t handle) {
    if (handle < 0) {
        _gfx_sh_sky_override = -1;
        return true;
    }
    if (handle >= GFX_MAX_SHADERS || !_gfx_shaders[handle].active) return false;
    _gfx_sh_sky_override = handle;
    return true;
}

void gfx_set_env(float time_sec, float wind_strength, float day_hour) {
    _gfx_env_time = time_sec;
    _gfx_env_wind = wind_strength;
    _gfx_env_day_hour = day_hour;
}

void gfx_set_cull_face(bool enabled) {
#ifdef _WIN32
    if (!_gfx_headless) {
        if (enabled) glEnable(GL_CULL_FACE);
        else glDisable(GL_CULL_FACE);
    }
#else
    (void)enabled;
#endif
}

void gfx_destroy_shader(int32_t handle) {
    if (handle < 0 || handle >= GFX_MAX_SHADERS || !_gfx_shaders[handle].active) return;
#ifdef _WIN32
    if (!_gfx_headless && _gfx_shaders[handle].program && _glDeleteProgram) {
        _glDeleteProgram(_gfx_shaders[handle].program);
    }
#endif
    if (_gfx_sh_pbr_override == handle) _gfx_sh_pbr_override = -1;
    memset(&_gfx_shaders[handle], 0, sizeof(GfxShaderSlot));
    if (_gfx_stats.active_shaders > 0) _gfx_stats.active_shaders--;
}

int32_t gfx_default_pbr_shader(void) { return _gfx_sh_pbr; }
int32_t gfx_default_sky_shader(void) { return _gfx_sh_sky; }
int32_t gfx_default_shadow_shader(void) { return _gfx_sh_shadow; }

/* =====================================================================
 * VAO / VBO / EBO Procedural Mesh Creation
 * ===================================================================== */

static int32_t _gfx_upload_mesh(float *verts, int32_t vcount, uint32_t *indices, int32_t icount) {
    int32_t slot = -1;
    for (int32_t i = 0; i < GFX_MAX_MESHES; i++) {
        if (!_gfx_meshes[i].active) { slot = i; break; }
    }
    if (slot < 0) {
        free(verts);
        free(indices);
        return -1;
    }

    uint32_t vao = 0, vbo = 0, ebo = 0;
#ifdef _WIN32
    if (!_gfx_headless && _glGenVertexArrays && _glGenBuffers) {
        _glGenVertexArrays(1, &vao);
        _glGenBuffers(1, &vbo);
        _glGenBuffers(1, &ebo);
        _glBindVertexArray(vao);
        _glBindBuffer(GL_ARRAY_BUFFER, vbo);
        _glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)((size_t)vcount * 8 * sizeof(float)), verts, GL_STATIC_DRAW);
        _glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, ebo);
        _glBufferData(GL_ELEMENT_ARRAY_BUFFER, (GLsizeiptr)((size_t)icount * sizeof(uint32_t)), indices, GL_STATIC_DRAW);
        _glEnableVertexAttribArray(0);
        _glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, 8 * sizeof(float), (const void *)0);
        _glEnableVertexAttribArray(1);
        _glVertexAttribPointer(1, 3, GL_FLOAT, GL_FALSE, 8 * sizeof(float), (const void *)(uintptr_t)(3 * sizeof(float)));
        _glEnableVertexAttribArray(2);
        _glVertexAttribPointer(2, 2, GL_FLOAT, GL_FALSE, 8 * sizeof(float), (const void *)(uintptr_t)(6 * sizeof(float)));
        _glBindVertexArray(0);
    }
#endif

    _gfx_meshes[slot].active = true;
    _gfx_meshes[slot].vao = vao;
    _gfx_meshes[slot].vbo = vbo;
    _gfx_meshes[slot].ebo = ebo;
    _gfx_meshes[slot].vertex_count = vcount;
    _gfx_meshes[slot].index_count = icount;
    _gfx_meshes[slot].cpu_verts = verts;
    _gfx_meshes[slot].cpu_indices = indices;
    _gfx_stats.active_meshes++;
    return slot;
}

int32_t gfx_create_cube_mesh(float size) {
    if (!_gfx_initialized) return -1;
    float h = size * 0.5f;
    static const float faces[6][6] = {
        { 0, 0, 1,  1, 0, 0}, { 0, 0,-1, -1, 0, 0},
        { 1, 0, 0,  0, 0,-1}, {-1, 0, 0,  0, 0, 1},
        { 0, 1, 0,  1, 0, 0}, { 0,-1, 0,  1, 0, 0}
    };
    float *verts = (float *)malloc(24 * 8 * sizeof(float));
    uint32_t *idx = (uint32_t *)malloc(36 * sizeof(uint32_t));
    if (!verts || !idx) { free(verts); free(idx); return -1; }

    int vi = 0, ii = 0;
    for (int f = 0; f < 6; f++) {
        float nx = faces[f][0], ny = faces[f][1], nz = faces[f][2];
        float rx = faces[f][3], ry = faces[f][4], rz = faces[f][5];
        float ux = ny * rz - nz * ry;
        float uy = nz * rx - nx * rz;
        float uz = nx * ry - ny * rx;
        static const float cu[4] = {-1.0f, 1.0f, 1.0f, -1.0f};
        static const float cv[4] = {-1.0f,-1.0f, 1.0f,  1.0f};
        static const float tu[4] = { 0.0f, 1.0f, 1.0f,  0.0f};
        static const float tv[4] = { 0.0f, 0.0f, 1.0f,  1.0f};
        uint32_t base = (uint32_t)vi;
        for (int c = 0; c < 4; c++) {
            float *v = &verts[vi * 8];
            v[0] = (nx + cu[c] * rx + cv[c] * ux) * h;
            v[1] = (ny + cu[c] * ry + cv[c] * uy) * h;
            v[2] = (nz + cu[c] * rz + cv[c] * uz) * h;
            v[3] = nx; v[4] = ny; v[5] = nz;
            v[6] = tu[c]; v[7] = tv[c];
            vi++;
        }
        idx[ii++] = base; idx[ii++] = base + 1; idx[ii++] = base + 2;
        idx[ii++] = base; idx[ii++] = base + 2; idx[ii++] = base + 3;
    }
    return _gfx_upload_mesh(verts, 24, idx, 36);
}

int32_t gfx_create_sphere_mesh(float radius, int32_t rings, int32_t sectors) {
    if (!_gfx_initialized) return -1;
    if (rings < 4) rings = 4;
    if (sectors < 6) sectors = 6;
    int32_t vcount = (rings + 1) * (sectors + 1);
    int32_t icount = rings * sectors * 6;
    float *verts = (float *)malloc((size_t)vcount * 8 * sizeof(float));
    uint32_t *idx = (uint32_t *)malloc((size_t)icount * sizeof(uint32_t));
    if (!verts || !idx) { free(verts); free(idx); return -1; }

    int vi = 0;
    for (int r = 0; r <= rings; r++) {
        float v = (float)r / (float)rings;
        float phi = v * (float)M_PI;
        for (int s = 0; s <= sectors; s++) {
            float u = (float)s / (float)sectors;
            float theta = u * 2.0f * (float)M_PI;
            float nx = cosf(theta) * sinf(phi);
            float ny = cosf(phi);
            float nz = sinf(theta) * sinf(phi);
            float *dst = &verts[vi * 8];
            dst[0] = nx * radius; dst[1] = ny * radius; dst[2] = nz * radius;
            dst[3] = nx;          dst[4] = ny;          dst[5] = nz;
            dst[6] = u;           dst[7] = v;
            vi++;
        }
    }
    int ii = 0;
    for (int r = 0; r < rings; r++) {
        for (int s = 0; s < sectors; s++) {
            uint32_t a = (uint32_t)(r * (sectors + 1) + s);
            uint32_t b = a + (uint32_t)(sectors + 1);
            idx[ii++] = a;     idx[ii++] = b;     idx[ii++] = a + 1;
            idx[ii++] = a + 1; idx[ii++] = b;     idx[ii++] = b + 1;
        }
    }
    return _gfx_upload_mesh(verts, vcount, idx, icount);
}

int32_t gfx_create_plane_mesh(float width, float depth, int32_t subdiv) {
    if (!_gfx_initialized) return -1;
    if (subdiv < 1) subdiv = 1;
    int32_t vcount = (subdiv + 1) * (subdiv + 1);
    int32_t icount = subdiv * subdiv * 6;
    float *verts = (float *)malloc((size_t)vcount * 8 * sizeof(float));
    uint32_t *idx = (uint32_t *)malloc((size_t)icount * sizeof(uint32_t));
    if (!verts || !idx) { free(verts); free(idx); return -1; }

    int vi = 0;
    for (int z = 0; z <= subdiv; z++) {
        float vz = (float)z / (float)subdiv;
        for (int x = 0; x <= subdiv; x++) {
            float vx = (float)x / (float)subdiv;
            float *dst = &verts[vi * 8];
            dst[0] = (vx - 0.5f) * width;
            dst[1] = 0.0f;
            dst[2] = (vz - 0.5f) * depth;
            dst[3] = 0.0f; dst[4] = 1.0f; dst[5] = 0.0f;
            dst[6] = vx;   dst[7] = vz;
            vi++;
        }
    }
    int ii = 0;
    for (int z = 0; z < subdiv; z++) {
        for (int x = 0; x < subdiv; x++) {
            uint32_t a = (uint32_t)(z * (subdiv + 1) + x);
            uint32_t b = a + (uint32_t)(subdiv + 1);
            idx[ii++] = a;     idx[ii++] = b;     idx[ii++] = a + 1;
            idx[ii++] = a + 1; idx[ii++] = b;     idx[ii++] = b + 1;
        }
    }
    return _gfx_upload_mesh(verts, vcount, idx, icount);
}

float gfx_meadow_height(float x, float z, float hill_amp) {
    if (hill_amp <= 0.0001f) return 0.0f;
    float h = sinf(x * 0.065f) * cosf(z * 0.055f) * 0.65f
            + sinf(x * 0.13f + z * 0.09f + 1.2f) * 0.25f
            + cosf(z * 0.17f - x * 0.08f) * 0.10f;
    /* Keep center clearing gently flatter for hero vista */
    float r2 = x * x + z * z;
    float clear_factor = 0.25f + 0.75f * (r2 / (r2 + 42.0f));
    return h * hill_amp * clear_factor;
}

int32_t gfx_create_grass_blade_mesh(float width, float height) {
    float hw = width * 0.5f;
    float mw = hw * 0.58f;
    float tmp_v[5 * 8] = {
        -hw, 0.0f,           0.0f,           0.0f, 0.85f, 0.52f, 0.0f,  0.0f,
         hw, 0.0f,           0.0f,           0.0f, 0.85f, 0.52f, 1.0f,  0.0f,
        -mw, height * 0.52f, height * 0.09f, 0.0f, 0.92f, 0.39f, 0.15f, 0.52f,
         mw, height * 0.52f, height * 0.09f, 0.0f, 0.92f, 0.39f, 0.85f, 0.52f,
        0.0f, height,        height * 0.24f, 0.0f, 0.98f, 0.20f, 0.5f,  1.0f
    };
    uint32_t tmp_i[9] = { 0, 1, 3,  0, 3, 2,  2, 3, 4 };
    float *verts = (float *)malloc(sizeof(tmp_v));
    uint32_t *idx = (uint32_t *)malloc(sizeof(tmp_i));
    if (!verts || !idx) { free(verts); free(idx); return -1; }
    memcpy(verts, tmp_v, sizeof(tmp_v));
    memcpy(idx, tmp_i, sizeof(tmp_i));
    return _gfx_upload_mesh(verts, 5, idx, 9);
}

int32_t gfx_create_meadow_terrain_mesh(float size, int32_t subdiv, float hill_amp) {
    if (subdiv < 2) subdiv = 2;
    if (subdiv > 160) subdiv = 160;
    int32_t stride = subdiv + 1;
    int32_t vcount = stride * stride;
    int32_t icount = subdiv * subdiv * 6;
    float *verts = (float *)malloc((size_t)vcount * 8 * sizeof(float));
    uint32_t *idx = (uint32_t *)malloc((size_t)icount * sizeof(uint32_t));
    if (!verts || !idx) { free(verts); free(idx); return -1; }
    float half = size * 0.5f;
    float eps = 0.25f;
    for (int32_t iz = 0; iz <= subdiv; iz++) {
        float vz = (float)iz / (float)subdiv;
        float z = -half + vz * size;
        for (int32_t ix = 0; ix <= subdiv; ix++) {
            float vx = (float)ix / (float)subdiv;
            float x = -half + vx * size;
            float y = gfx_meadow_height(x, z, hill_amp);
            float hx = gfx_meadow_height(x + eps, z, hill_amp) - gfx_meadow_height(x - eps, z, hill_amp);
            float hz = gfx_meadow_height(x, z + eps, hill_amp) - gfx_meadow_height(x, z - eps, hill_amp);
            float nx = -hx / (2.0f * eps), ny = 1.0f, nz = -hz / (2.0f * eps);
            float nl = sqrtf(nx * nx + ny * ny + nz * nz);
            if (nl < 1e-5f) nl = 1.0f;
            float *v = &verts[(iz * stride + ix) * 8];
            v[0] = x; v[1] = y; v[2] = z;
            v[3] = nx / nl; v[4] = ny / nl; v[5] = nz / nl;
            v[6] = vx * 12.0f; v[7] = vz * 12.0f;
        }
    }
    int32_t p = 0;
    for (int32_t iz = 0; iz < subdiv; iz++) {
        for (int32_t ix = 0; ix < subdiv; ix++) {
            uint32_t a = (uint32_t)(iz * stride + ix);
            uint32_t b = a + 1;
            uint32_t c0 = a + (uint32_t)stride;
            uint32_t d = c0 + 1;
            idx[p++] = a; idx[p++] = c0; idx[p++] = b;
            idx[p++] = b; idx[p++] = c0; idx[p++] = d;
        }
    }
    return _gfx_upload_mesh(verts, vcount, idx, icount);
}

static inline void _gfx_set_v8(float *v, float px, float py, float pz, float nx, float ny, float nz, float u, float tv) {
    v[0] = px; v[1] = py; v[2] = pz; v[3] = nx; v[4] = ny; v[5] = nz; v[6] = u; v[7] = tv;
}

int32_t gfx_create_cone_mesh(float radius, float height, int32_t sectors) {
    if (sectors < 5) sectors = 5;
    if (sectors > 48) sectors = 48;
    int32_t vcount = sectors + 2;
    int32_t icount = sectors * 6;
    float *verts = (float *)malloc((size_t)vcount * 8 * sizeof(float));
    uint32_t *idx = (uint32_t *)malloc((size_t)icount * sizeof(uint32_t));
    if (!verts || !idx) { free(verts); free(idx); return -1; }
    _gfx_set_v8(&verts[0], 0.0f, 0.0f, 0.0f, 0.0f, -1.0f, 0.0f, 0.5f, 0.5f);
    _gfx_set_v8(&verts[(sectors + 1) * 8], 0.0f, height, 0.0f, 0.0f, 1.0f, 0.0f, 0.5f, 1.0f);
    float slope = radius / (height > 0.001f ? height : 1.0f);
    for (int32_t i = 0; i < sectors; i++) {
        float ang = (float)i * (2.0f * (float)M_PI) / (float)sectors;
        float ca = cosf(ang), sa = sinf(ang);
        float ny = slope;
        float nl = sqrtf(ca * ca + ny * ny + sa * sa);
        _gfx_set_v8(&verts[(1 + i) * 8], radius * ca, 0.0f, radius * sa, ca / nl, ny / nl, sa / nl, (float)i / (float)sectors, 0.0f);
    }
    int32_t p = 0;
    for (int32_t i = 0; i < sectors; i++) {
        uint32_t cur = (uint32_t)(1 + i);
        uint32_t nxt = (uint32_t)(1 + ((i + 1) % sectors));
        idx[p++] = cur; idx[p++] = (uint32_t)(sectors + 1); idx[p++] = nxt;
        idx[p++] = 0; idx[p++] = cur; idx[p++] = nxt;
    }
    return _gfx_upload_mesh(verts, vcount, idx, icount);
}

int32_t gfx_create_cylinder_mesh(float radius, float height, int32_t sectors) {
    if (sectors < 5) sectors = 5;
    if (sectors > 48) sectors = 48;
    int32_t vcount = sectors * 2;
    int32_t icount = sectors * 6;
    float *verts = (float *)malloc((size_t)vcount * 8 * sizeof(float));
    uint32_t *idx = (uint32_t *)malloc((size_t)icount * sizeof(uint32_t));
    if (!verts || !idx) { free(verts); free(idx); return -1; }
    for (int32_t i = 0; i < sectors; i++) {
        float ang = (float)i * (2.0f * (float)M_PI) / (float)sectors;
        float ca = cosf(ang), sa = sinf(ang);
        float u = (float)i / (float)sectors;
        _gfx_set_v8(&verts[(i * 2 + 0) * 8], radius * ca, 0.0f,   radius * sa, ca, 0.0f, sa, u, 0.0f);
        _gfx_set_v8(&verts[(i * 2 + 1) * 8], radius * ca, height, radius * sa, ca, 0.0f, sa, u, 1.0f);
    }
    int32_t p = 0;
    for (int32_t i = 0; i < sectors; i++) {
        uint32_t b0 = (uint32_t)(i * 2);
        uint32_t t0 = b0 + 1;
        uint32_t b1 = (uint32_t)(((i + 1) % sectors) * 2);
        uint32_t t1 = b1 + 1;
        idx[p++] = b0; idx[p++] = t0; idx[p++] = b1;
        idx[p++] = b1; idx[p++] = t0; idx[p++] = t1;
    }
    return _gfx_upload_mesh(verts, vcount, idx, icount);
}

int32_t gfx_mesh_vertex_count(int32_t handle) {
    if (handle < 0 || handle >= GFX_MAX_MESHES || !_gfx_meshes[handle].active) return 0;
    return _gfx_meshes[handle].vertex_count;
}

int32_t gfx_mesh_index_count(int32_t handle) {
    if (handle < 0 || handle >= GFX_MAX_MESHES || !_gfx_meshes[handle].active) return 0;
    return _gfx_meshes[handle].index_count;
}

void gfx_destroy_mesh(int32_t handle) {
    if (handle < 0 || handle >= GFX_MAX_MESHES || !_gfx_meshes[handle].active) return;
#ifdef _WIN32
    if (!_gfx_headless && _glDeleteVertexArrays && _glDeleteBuffers) {
        if (_gfx_meshes[handle].vao) _glDeleteVertexArrays(1, &_gfx_meshes[handle].vao);
        if (_gfx_meshes[handle].vbo) _glDeleteBuffers(1, &_gfx_meshes[handle].vbo);
        if (_gfx_meshes[handle].ebo) _glDeleteBuffers(1, &_gfx_meshes[handle].ebo);
    }
#endif
    free(_gfx_meshes[handle].cpu_verts);
    free(_gfx_meshes[handle].cpu_indices);
    memset(&_gfx_meshes[handle], 0, sizeof(GfxMeshSlot));
    if (_gfx_stats.active_meshes > 0) _gfx_stats.active_meshes--;
}

/* =====================================================================
 * Lifecycle: Init (Win32 OpenGL 3.3 Core or Headless) & Shutdown
 * ===================================================================== */

static void _gfx_init_common(int32_t width, int32_t height, bool headless) {
    memset(_gfx_meshes, 0, sizeof(_gfx_meshes));
    memset(_gfx_shaders, 0, sizeof(_gfx_shaders));
    memset(&_gfx_stats, 0, sizeof(_gfx_stats));

    _gfx_w = width > 0 ? width : 1280;
    _gfx_h = height > 0 ? height : 720;
    _gfx_headless = headless;
    _gfx_initialized = true;
    _gfx_open = true;
    _gfx_in_shadow_pass = false;

    _gfx_stats.gl_major = GFX_GL_MAJOR;
    _gfx_stats.gl_minor = GFX_GL_MINOR;
    _gfx_stats.is_core_profile = true;
    _gfx_stats.headless = headless;

    _gfx_cam.eye_x = 0.0f; _gfx_cam.eye_y = 3.0f; _gfx_cam.eye_z = 8.0f;
    _gfx_cam.target_x = 0.0f; _gfx_cam.target_y = 0.0f; _gfx_cam.target_z = 0.0f;
    _gfx_cam.fov_deg = 60.0f; _gfx_cam.near_plane = 0.1f; _gfx_cam.far_plane = 500.0f;

    _gfx_light.dir_x = -0.45f; _gfx_light.dir_y = -0.82f; _gfx_light.dir_z = -0.35f;
    _gfx_light.color_r = 1.0f; _gfx_light.color_g = 0.96f; _gfx_light.color_b = 0.90f;
    _gfx_light.intensity = 2.4f; _gfx_light.cast_shadows = true;

    _gfx_recompute_matrices();

    _gfx_sh_pbr_override = -1;
    _gfx_sh_pbr = gfx_compile_shader(GFX_PBR_VERT_330, GFX_PBR_FRAG_330);
    _gfx_sh_shadow = gfx_compile_shader(GFX_SHADOW_VERT_330, GFX_SHADOW_FRAG_330);
    _gfx_sh_sky = gfx_compile_shader(GFX_SKY_VERT_330, GFX_SKY_FRAG_330);
    _gfx_sky_mesh = gfx_create_sphere_mesh(1.0f, 16, 24);

#ifdef _WIN32
    if (!headless && _glGenFramebuffers && _glGenBuffers) {
        _glGenFramebuffers(1, &_gfx_shadow_fbo);
        glGenTextures(1, &_gfx_shadow_tex);
        glBindTexture(GL_TEXTURE_2D, _gfx_shadow_tex);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_DEPTH_COMPONENT24, GFX_SHADOW_MAP_SIZE, GFX_SHADOW_MAP_SIZE, 0, GL_DEPTH_COMPONENT, GL_FLOAT, NULL);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_BORDER);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_BORDER);
        float border[4] = {1.0f, 1.0f, 1.0f, 1.0f};
        glTexParameterfv(GL_TEXTURE_2D, GL_TEXTURE_BORDER_COLOR, border);
        _glBindFramebuffer(GL_FRAMEBUFFER, _gfx_shadow_fbo);
        _glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, _gfx_shadow_tex, 0);
        glDrawBuffer(GL_NONE);
        glReadBuffer(GL_NONE);
        _glBindFramebuffer(GL_FRAMEBUFFER, 0);
        _glGenBuffers(1, &_gfx_inst_vbo);
        glEnable(GL_DEPTH_TEST);
        glEnable(GL_CULL_FACE);
        glCullFace(GL_BACK);
    }
#endif
}

int32_t gfx_init_headless(int32_t width, int32_t height) {
    if (_gfx_initialized) gfx_shutdown();
    _gfx_init_common(width, height, true);
    return 1;
}

int32_t gfx_init(const char *title, int32_t width, int32_t height) {
    if (_gfx_initialized) gfx_shutdown();
#ifdef _WIN32
    WNDCLASSA wc;
    memset(&wc, 0, sizeof(wc));
    wc.style = CS_OWNDC;
    wc.lpfnWndProc = _gfx_wnd_proc;
    wc.hInstance = GetModuleHandleA(NULL);
    wc.lpszClassName = "CADL_GFX_GL33_WIN";
    wc.hCursor = LoadCursorA(NULL, IDC_ARROW);
    RegisterClassA(&wc);

    RECT rc = { 0, 0, width, height };
    DWORD style = WS_OVERLAPPEDWINDOW;
    AdjustWindowRect(&rc, style, FALSE);
    _gfx_hwnd = CreateWindowExA(0, wc.lpszClassName, title ? title : "CADL GFX (GL 3.3 Core)",
                                style, CW_USEDEFAULT, CW_USEDEFAULT,
                                rc.right - rc.left, rc.bottom - rc.top,
                                NULL, NULL, wc.hInstance, NULL);
    if (!_gfx_hwnd) return gfx_init_headless(width, height);
    _gfx_hdc = GetDC(_gfx_hwnd);

    PIXELFORMATDESCRIPTOR pfd;
    memset(&pfd, 0, sizeof(pfd));
    pfd.nSize = sizeof(pfd);
    pfd.nVersion = 1;
    pfd.dwFlags = PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL | PFD_DOUBLEBUFFER;
    pfd.iPixelType = PFD_TYPE_RGBA;
    pfd.cColorBits = 32;
    pfd.cDepthBits = 24;
    pfd.iLayerType = PFD_MAIN_PLANE;
    int pf = ChoosePixelFormat(_gfx_hdc, &pfd);
    if (!pf || !SetPixelFormat(_gfx_hdc, pf, &pfd)) {
        fprintf(stderr, "[cadl-gfx] SetPixelFormat failed; falling back to headless mode.\n");
        return gfx_init_headless(width, height);
    }

    HGLRC tmp_ctx = wglCreateContext(_gfx_hdc);
    if (!tmp_ctx || !wglMakeCurrent(_gfx_hdc, tmp_ctx)) {
        fprintf(stderr, "[cadl-gfx] wglCreateContext failed; falling back to headless mode.\n");
        if (tmp_ctx) wglDeleteContext(tmp_ctx);
        return gfx_init_headless(width, height);
    }

    PFNWGLCREATECONTEXTATTRIBSARBPROC wglCreateContextAttribsARB =
        (PFNWGLCREATECONTEXTATTRIBSARBPROC)_gfx_get_proc("wglCreateContextAttribsARB");
    if (wglCreateContextAttribsARB) {
        int attribs[] = {
            WGL_CONTEXT_MAJOR_VERSION_ARB, 3,
            WGL_CONTEXT_MINOR_VERSION_ARB, 3,
            WGL_CONTEXT_PROFILE_MASK_ARB, WGL_CONTEXT_CORE_PROFILE_BIT_ARB,
            0
        };
        _gfx_hglrc = wglCreateContextAttribsARB(_gfx_hdc, 0, attribs);
        if (_gfx_hglrc) {
            wglMakeCurrent(NULL, NULL);
            wglDeleteContext(tmp_ctx);
            wglMakeCurrent(_gfx_hdc, _gfx_hglrc);
        } else {
            _gfx_hglrc = tmp_ctx;
        }
    } else {
        _gfx_hglrc = tmp_ctx;
    }

    if (!_gfx_load_gl33_procs()) {
        return gfx_init_headless(width, height);
    }
    const char *ver = (const char *)glGetString(GL_VERSION);
    const char *ren = (const char *)glGetString(GL_RENDERER);
    fprintf(stderr, "[cadl-gfx] OpenGL context ready: %s (%s)\n", ver ? ver : "unknown", ren ? ren : "unknown");
    fflush(stderr);
    _gfx_init_common(width, height, false);
    ShowWindow(_gfx_hwnd, SW_SHOW);
    UpdateWindow(_gfx_hwnd);
    SetForegroundWindow(_gfx_hwnd);
    SetFocus(_gfx_hwnd);
    return 1;
#else
    (void)title;
    return gfx_init_headless(width, height);
#endif
}

void gfx_shutdown(void) {
    if (!_gfx_initialized) return;
    for (int32_t i = 0; i < GFX_MAX_MESHES; i++) {
        if (_gfx_meshes[i].active) gfx_destroy_mesh(i);
    }
    for (int32_t i = 0; i < GFX_MAX_SHADERS; i++) {
        if (_gfx_shaders[i].active) gfx_destroy_shader(i);
    }
    free(_gfx_batch_buf);
    _gfx_batch_buf = NULL;
    _gfx_batch_count = 0;
    _gfx_batch_cap = 0;
    _gfx_batch_mesh = -1;

#ifdef _WIN32
    if (!_gfx_headless) {
        if (_gfx_inst_vbo && _glDeleteBuffers) { _glDeleteBuffers(1, &_gfx_inst_vbo); _gfx_inst_vbo = 0; }
        if (_gfx_shadow_fbo && _glDeleteFramebuffers) { _glDeleteFramebuffers(1, &_gfx_shadow_fbo); _gfx_shadow_fbo = 0; }
        if (_gfx_shadow_tex) { glDeleteTextures(1, &_gfx_shadow_tex); _gfx_shadow_tex = 0; }
    }
    if (_gfx_hglrc) { wglMakeCurrent(NULL, NULL); wglDeleteContext(_gfx_hglrc); _gfx_hglrc = NULL; }
    if (_gfx_hwnd && _gfx_hdc) { ReleaseDC(_gfx_hwnd, _gfx_hdc); _gfx_hdc = NULL; }
    if (_gfx_cursor_hidden) { ShowCursor(TRUE); _gfx_cursor_hidden = false; }
    _gfx_mouse_locked = false;
    if (_gfx_hwnd) { DestroyWindow(_gfx_hwnd); _gfx_hwnd = NULL; }
#endif

    _gfx_initialized = false;
    _gfx_open = false;
}

bool gfx_is_open(void) { return _gfx_open; }

bool gfx_poll_events(void) {
    _gfx_mouse_dx = 0.0f;
    _gfx_mouse_dy = 0.0f;
#ifdef _WIN32
    if (!_gfx_headless && _gfx_hwnd) {
        MSG msg;
        while (PeekMessageA(&msg, NULL, 0, 0, PM_REMOVE)) {
            if (msg.message == WM_QUIT) _gfx_open = false;
            TranslateMessage(&msg);
            DispatchMessageA(&msg);
        }
        if (_gfx_mouse_locked && GetForegroundWindow() == _gfx_hwnd) {
            RECT rc;
            if (GetClientRect(_gfx_hwnd, &rc)) {
                POINT center;
                center.x = (rc.right - rc.left) / 2;
                center.y = (rc.bottom - rc.top) / 2;
                ClientToScreen(_gfx_hwnd, &center);
                POINT pt;
                if (GetCursorPos(&pt)) {
                    _gfx_mouse_dx = (float)(pt.x - center.x);
                    _gfx_mouse_dy = (float)(pt.y - center.y);
                }
                SetCursorPos(center.x, center.y);
            }
        }
    }
#endif
    return _gfx_open;
}

void gfx_begin_frame(float r, float g, float b) {
    if (!_gfx_initialized) return;
    _gfx_stats.draw_calls = 0;
    _gfx_stats.instanced_draw_calls = 0;
    _gfx_stats.total_instances = 0;
    _gfx_stats.triangles_submitted = 0;
    _gfx_stats.shadow_pass_completed = false;
    _gfx_stats.sky_dome_drawn = false;
    _gfx_stats.sky_cull_disabled = false;
#ifdef _WIN32
    if (!_gfx_headless) {
        glViewport(0, 0, _gfx_w, _gfx_h);
        glClearColor(r, g, b, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT);
    }
#else
    (void)r; (void)g; (void)b;
#endif
}

void gfx_end_frame(void) {
#ifdef _WIN32
    if (!_gfx_headless && _gfx_hdc) {
        SwapBuffers(_gfx_hdc);
    }
#endif
}

/* =====================================================================
 * Camera, Lighting, Shadow Pass & Sky Dome (Fixed Back-Face Culling!)
 * ===================================================================== */

void gfx_set_camera(GfxCamera cam) {
    _gfx_cam = cam;
    _gfx_recompute_matrices();
}

void gfx_set_dir_light(GfxDirLight light) {
    _gfx_light = light;
    _gfx_recompute_matrices();
}

void gfx_begin_shadow_pass(void) {
    if (!_gfx_initialized) return;
    _gfx_in_shadow_pass = true;
#ifdef _WIN32
    if (!_gfx_headless && _glBindFramebuffer && _gfx_shadow_fbo) {
        _glBindFramebuffer(GL_FRAMEBUFFER, _gfx_shadow_fbo);
        glViewport(0, 0, GFX_SHADOW_MAP_SIZE, GFX_SHADOW_MAP_SIZE);
        glClear(GL_DEPTH_BUFFER_BIT);
    }
#endif
}

void gfx_end_shadow_pass(void) {
    if (!_gfx_initialized) return;
    _gfx_in_shadow_pass = false;
    _gfx_stats.shadow_pass_completed = true;
#ifdef _WIN32
    if (!_gfx_headless && _glBindFramebuffer) {
        _glBindFramebuffer(GL_FRAMEBUFFER, 0);
        glViewport(0, 0, _gfx_w, _gfx_h);
    }
#endif
}

void gfx_draw_sky_dome(GfxSkyParams sky) {
    if (!_gfx_initialized || _gfx_sky_mesh < 0 || !_gfx_meshes[_gfx_sky_mesh].active) return;
    /* Strip camera translation so sky dome is always centered on eye */
    float view_no_trans[16];
    memcpy(view_no_trans, _gfx_view, sizeof(view_no_trans));
    view_no_trans[12] = 0.0f; view_no_trans[13] = 0.0f; view_no_trans[14] = 0.0f;
    float vp_sky[16];
    _gfx_m4_mul(vp_sky, _gfx_proj, view_no_trans);

    _gfx_fog_r = sky.horizon_r;
    _gfx_fog_g = sky.horizon_g;
    _gfx_fog_b = sky.horizon_b;
#ifdef _WIN32
    int32_t active_sky = (_gfx_sh_sky_override >= 0 && _gfx_sh_sky_override < GFX_MAX_SHADERS && _gfx_shaders[_gfx_sh_sky_override].active) ? _gfx_sh_sky_override : _gfx_sh_sky;
    if (!_gfx_headless && active_sky >= 0 && _glUseProgram && _glBindVertexArray) {
        GLuint prog = _gfx_shaders[active_sky].program;
        if (prog == 0) { _gfx_stats.sky_dome_drawn = true; _gfx_stats.sky_cull_disabled = true; return; }
        /* CRITICAL FIX: disable GL_CULL_FACE so interior sky dome faces are never culled! */
        GLboolean had_cull = glIsEnabled(GL_CULL_FACE);
        glDisable(GL_CULL_FACE);
        glDepthMask(GL_FALSE);
        glDepthFunc(GL_LEQUAL);

        _glUseProgram(prog);
        _glUniformMatrix4fv(_glGetUniformLocation(prog, "uViewProjNoTrans"), 1, GL_FALSE, vp_sky);
        _glUniform3f(_glGetUniformLocation(prog, "uZenith"), sky.zenith_r, sky.zenith_g, sky.zenith_b);
        _glUniform3f(_glGetUniformLocation(prog, "uHorizon"), sky.horizon_r, sky.horizon_g, sky.horizon_b);
        _glUniform3f(_glGetUniformLocation(prog, "uGround"), sky.ground_r, sky.ground_g, sky.ground_b);
        _glUniform3f(_glGetUniformLocation(prog, "uSunDir"), sky.sun_x, sky.sun_y, sky.sun_z);
        _glUniform1f(_glGetUniformLocation(prog, "uSunIntensity"), sky.sun_intensity);
        _glUniform1f(_glGetUniformLocation(prog, "uTime"), _gfx_env_time);
        _glUniform1f(_glGetUniformLocation(prog, "uDayHour"), _gfx_env_day_hour);

        _glBindVertexArray(_gfx_meshes[_gfx_sky_mesh].vao);
        glDrawElements(GL_TRIANGLES, _gfx_meshes[_gfx_sky_mesh].index_count, GL_UNSIGNED_INT, 0);
        _glBindVertexArray(0);

        glDepthFunc(GL_LESS);
        glDepthMask(GL_TRUE);
        if (had_cull) glEnable(GL_CULL_FACE);
    }
#else
    (void)sky;
    (void)vp_sky;
#endif

    _gfx_stats.sky_dome_drawn = true;
    _gfx_stats.sky_cull_disabled = true;
    _gfx_stats.draw_calls++;
    _gfx_stats.triangles_submitted += _gfx_meshes[_gfx_sky_mesh].index_count / 3;
}

/* =====================================================================
 * Single & Hardware-Instanced PBR Draw Calls
 * ===================================================================== */

void gfx_draw_mesh_scaled(int32_t mesh_handle, float px, float py, float pz, float rot_y, float sx, float sy, float sz, GfxMaterial mat) {
    if (!_gfx_initialized || mesh_handle < 0 || mesh_handle >= GFX_MAX_MESHES || !_gfx_meshes[mesh_handle].active) return;
    float model[16];
    _gfx_m4_trs(model, px, py, pz, rot_y, sx, sy, sz);

#ifdef _WIN32
    if (!_gfx_headless && _glUseProgram && _glBindVertexArray) {
        int32_t active_pbr = (_gfx_sh_pbr_override >= 0 && _gfx_sh_pbr_override < GFX_MAX_SHADERS && _gfx_shaders[_gfx_sh_pbr_override].active) ? _gfx_sh_pbr_override : _gfx_sh_pbr;
        int32_t sh = _gfx_in_shadow_pass ? _gfx_sh_shadow : active_pbr;
        if (sh >= 0 && _gfx_shaders[sh].active) {
            GLuint prog = _gfx_shaders[sh].program;
            if (prog == 0) return;
            _glUseProgram(prog);
            _glUniformMatrix4fv(_glGetUniformLocation(prog, "uModel"), 1, GL_FALSE, model);
            _glUniformMatrix4fv(_glGetUniformLocation(prog, "uLightSpace"), 1, GL_FALSE, _gfx_light_space);
            _glUniform1i(_glGetUniformLocation(prog, "uUseInstancing"), 0);
            if (!_gfx_in_shadow_pass) {
                _glUniformMatrix4fv(_glGetUniformLocation(prog, "uViewProj"), 1, GL_FALSE, _gfx_view_proj);
                _glUniform3f(_glGetUniformLocation(prog, "uCamPos"), _gfx_cam.eye_x, _gfx_cam.eye_y, _gfx_cam.eye_z);
                _glUniform3f(_glGetUniformLocation(prog, "uLightDir"), _gfx_light.dir_x, _gfx_light.dir_y, _gfx_light.dir_z);
                _glUniform3f(_glGetUniformLocation(prog, "uLightColor"), _gfx_light.color_r, _gfx_light.color_g, _gfx_light.color_b);
                _glUniform1f(_glGetUniformLocation(prog, "uLightIntensity"), _gfx_light.intensity);
                _glUniform3f(_glGetUniformLocation(prog, "uAlbedo"), mat.albedo_r, mat.albedo_g, mat.albedo_b);
                _glUniform1f(_glGetUniformLocation(prog, "uMetallic"), mat.metallic);
                _glUniform1f(_glGetUniformLocation(prog, "uRoughness"), mat.roughness);
                _glUniform1f(_glGetUniformLocation(prog, "uAO"), mat.ao > 0.0f ? mat.ao : 1.0f);
                _glUniform1f(_glGetUniformLocation(prog, "uEmissive"), mat.emissive);
                _glUniform1i(_glGetUniformLocation(prog, "uUseShadows"), _gfx_light.cast_shadows ? 1 : 0);
                _glUniform1f(_glGetUniformLocation(prog, "uTime"), _gfx_env_time);
                _glUniform1f(_glGetUniformLocation(prog, "uWindStrength"), _gfx_env_wind);
                _glUniform1f(_glGetUniformLocation(prog, "uDayHour"), _gfx_env_day_hour);
                _glUniform3f(_glGetUniformLocation(prog, "uFogColor"), _gfx_fog_r, _gfx_fog_g, _gfx_fog_b);
                if (_gfx_shadow_tex && _glActiveTexture) {
                    _glActiveTexture(GL_TEXTURE1);
                    glBindTexture(GL_TEXTURE_2D, _gfx_shadow_tex);
                    _glUniform1i(_glGetUniformLocation(prog, "uShadowMap"), 1);
                }
            }
            _glBindVertexArray(_gfx_meshes[mesh_handle].vao);
            glDrawElements(GL_TRIANGLES, _gfx_meshes[mesh_handle].index_count, GL_UNSIGNED_INT, 0);
            _glBindVertexArray(0);
        }
    }
#else
    (void)mat;
#endif

    _gfx_stats.draw_calls++;
    _gfx_stats.triangles_submitted += _gfx_meshes[mesh_handle].index_count / 3;
}

void gfx_draw_mesh(int32_t mesh_handle, float px, float py, float pz, float rot_y, float scale, GfxMaterial mat) {
    gfx_draw_mesh_scaled(mesh_handle, px, py, pz, rot_y, scale, scale, scale, mat);
}

void gfx_instance_begin(int32_t mesh_handle) {
    _gfx_batch_mesh = mesh_handle;
    _gfx_batch_count = 0;
}

bool gfx_instance_push(GfxInstance inst) {
    if (_gfx_batch_mesh < 0 || _gfx_batch_count >= GFX_MAX_INSTANCES) return false;
    if (_gfx_batch_count >= _gfx_batch_cap) {
        int32_t new_cap = _gfx_batch_cap < 256 ? 256 : _gfx_batch_cap * 2;
        if (new_cap > GFX_MAX_INSTANCES) new_cap = GFX_MAX_INSTANCES;
        GfxInstanceGPU *nb = (GfxInstanceGPU *)realloc(_gfx_batch_buf, (size_t)new_cap * sizeof(GfxInstanceGPU));
        if (!nb) return false;
        _gfx_batch_buf = nb;
        _gfx_batch_cap = new_cap;
    }
    GfxInstanceGPU *dst = &_gfx_batch_buf[_gfx_batch_count++];
    _gfx_m4_trs(dst->model, inst.px, inst.py, inst.pz, inst.rot_y, inst.sx, inst.sy, inst.sz);
    dst->color[0] = inst.r;
    dst->color[1] = inst.g;
    dst->color[2] = inst.b;
    return true;
}

int32_t gfx_instance_flush(GfxMaterial mat) {
    int32_t count = _gfx_batch_count;
    int32_t mh = _gfx_batch_mesh;
    _gfx_batch_count = 0;
    _gfx_batch_mesh = -1;
    if (!_gfx_initialized || count <= 0 || mh < 0 || mh >= GFX_MAX_MESHES || !_gfx_meshes[mh].active) {
        return 0;
    }

#ifdef _WIN32
    if (!_gfx_headless && _glBindVertexArray && _glBindBuffer && _glDrawElementsInstanced && _gfx_inst_vbo) {
        int32_t active_pbr = (_gfx_sh_pbr_override >= 0 && _gfx_sh_pbr_override < GFX_MAX_SHADERS && _gfx_shaders[_gfx_sh_pbr_override].active) ? _gfx_sh_pbr_override : _gfx_sh_pbr;
        int32_t sh = _gfx_in_shadow_pass ? _gfx_sh_shadow : active_pbr;
        if (sh >= 0 && _gfx_shaders[sh].active) {
            GLuint prog = _gfx_shaders[sh].program;
            if (prog == 0) return count;
            _glUseProgram(prog);
            _glUniformMatrix4fv(_glGetUniformLocation(prog, "uLightSpace"), 1, GL_FALSE, _gfx_light_space);
            _glUniform1i(_glGetUniformLocation(prog, "uUseInstancing"), 1);
            if (!_gfx_in_shadow_pass) {
                _glUniformMatrix4fv(_glGetUniformLocation(prog, "uViewProj"), 1, GL_FALSE, _gfx_view_proj);
                _glUniform3f(_glGetUniformLocation(prog, "uCamPos"), _gfx_cam.eye_x, _gfx_cam.eye_y, _gfx_cam.eye_z);
                _glUniform3f(_glGetUniformLocation(prog, "uLightDir"), _gfx_light.dir_x, _gfx_light.dir_y, _gfx_light.dir_z);
                _glUniform3f(_glGetUniformLocation(prog, "uLightColor"), _gfx_light.color_r, _gfx_light.color_g, _gfx_light.color_b);
                _glUniform1f(_glGetUniformLocation(prog, "uLightIntensity"), _gfx_light.intensity);
                _glUniform3f(_glGetUniformLocation(prog, "uAlbedo"), mat.albedo_r, mat.albedo_g, mat.albedo_b);
                _glUniform1f(_glGetUniformLocation(prog, "uMetallic"), mat.metallic);
                _glUniform1f(_glGetUniformLocation(prog, "uRoughness"), mat.roughness);
                _glUniform1f(_glGetUniformLocation(prog, "uAO"), mat.ao > 0.0f ? mat.ao : 1.0f);
                _glUniform1f(_glGetUniformLocation(prog, "uEmissive"), mat.emissive);
                _glUniform1i(_glGetUniformLocation(prog, "uUseShadows"), _gfx_light.cast_shadows ? 1 : 0);
                _glUniform1f(_glGetUniformLocation(prog, "uTime"), _gfx_env_time);
                _glUniform1f(_glGetUniformLocation(prog, "uWindStrength"), _gfx_env_wind);
                _glUniform1f(_glGetUniformLocation(prog, "uDayHour"), _gfx_env_day_hour);
                _glUniform3f(_glGetUniformLocation(prog, "uFogColor"), _gfx_fog_r, _gfx_fog_g, _gfx_fog_b);
                if (_gfx_shadow_tex && _glActiveTexture) {
                    _glActiveTexture(GL_TEXTURE1);
                    glBindTexture(GL_TEXTURE_2D, _gfx_shadow_tex);
                    _glUniform1i(_glGetUniformLocation(prog, "uShadowMap"), 1);
                }
            }
            _glBindVertexArray(_gfx_meshes[mh].vao);
            _glBindBuffer(GL_ARRAY_BUFFER, _gfx_inst_vbo);
            _glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)((size_t)count * sizeof(GfxInstanceGPU)), _gfx_batch_buf, GL_DYNAMIC_DRAW);
            for (GLuint col = 0; col < 4; col++) {
                _glEnableVertexAttribArray(3 + col);
                _glVertexAttribPointer(3 + col, 4, GL_FLOAT, GL_FALSE, sizeof(GfxInstanceGPU), (const void *)(uintptr_t)(col * 4 * sizeof(float)));
                _glVertexAttribDivisor(3 + col, 1);
            }
            _glEnableVertexAttribArray(7);
            _glVertexAttribPointer(7, 3, GL_FLOAT, GL_FALSE, sizeof(GfxInstanceGPU), (const void *)(uintptr_t)(16 * sizeof(float)));
            _glVertexAttribDivisor(7, 1);
            _glDrawElementsInstanced(GL_TRIANGLES, _gfx_meshes[mh].index_count, GL_UNSIGNED_INT, 0, count);
            for (GLuint attr = 3; attr <= 7; attr++) {
                _glDisableVertexAttribArray(attr);
            }
            _glBindVertexArray(0);
        }
    }
#else
    (void)mat;
#endif

    _gfx_stats.draw_calls++;
    _gfx_stats.instanced_draw_calls++;
    _gfx_stats.total_instances += count;
    _gfx_stats.triangles_submitted += (_gfx_meshes[mh].index_count / 3) * count;
    return count;
}

/* =====================================================================
 * Diagnostics & Matrix Verification
 * ===================================================================== */

GfxStats gfx_get_stats(void) { return _gfx_stats; }

float gfx_view_proj_checksum(void) {
    float s = 0.0f;
    for (int i = 0; i < 16; i++) s += fabsf(_gfx_view_proj[i]);
    return s;
}

float gfx_light_space_checksum(void) {
    float s = 0.0f;
    for (int i = 0; i < 16; i++) s += fabsf(_gfx_light_space[i]);
    return s;
}

/* =====================================================================
 * v14D Game Input, Window Title & OpenGL 3.3 Core 2D HUD Overlay
 * ===================================================================== */

bool gfx_key_down(int32_t vk) {
    if (vk < 0 || vk >= 256) return false;
    if (_gfx_keys[vk]) return true;
#ifdef _WIN32
    if (!_gfx_headless && _gfx_hwnd && GetForegroundWindow() == _gfx_hwnd) {
        if ((GetAsyncKeyState(vk) & 0x8000) != 0) return true;
    }
#endif
    return false;
}

void gfx_set_mouse_locked(bool locked) {
    _gfx_mouse_locked = locked;
    _gfx_mouse_dx = 0.0f;
    _gfx_mouse_dy = 0.0f;
#ifdef _WIN32
    if (!_gfx_headless && _gfx_hwnd) {
        if (locked) {
            if (!_gfx_cursor_hidden) {
                ShowCursor(FALSE);
                _gfx_cursor_hidden = true;
            }
            RECT rc;
            if (GetClientRect(_gfx_hwnd, &rc)) {
                POINT center;
                center.x = (rc.right - rc.left) / 2;
                center.y = (rc.bottom - rc.top) / 2;
                ClientToScreen(_gfx_hwnd, &center);
                SetCursorPos(center.x, center.y);
            }
        } else {
            if (_gfx_cursor_hidden) {
                ShowCursor(TRUE);
                _gfx_cursor_hidden = false;
            }
        }
    }
#endif
}

bool gfx_is_mouse_locked(void) {
    return _gfx_mouse_locked;
}

float gfx_mouse_dx(void) {
    return _gfx_mouse_dx;
}

float gfx_mouse_dy(void) {
    return _gfx_mouse_dy;
}

void gfx_set_title(const char *title) {
#ifdef _WIN32
    if (!_gfx_headless && _gfx_hwnd && title) {
        SetWindowTextA(_gfx_hwnd, title);
    }
#else
    (void)title;
#endif
}

#ifdef _WIN32
static GLuint _gfx_hud_prog = 0;
static GLuint _gfx_hud_vao = 0;
static GLuint _gfx_hud_vbo = 0;

static void _gfx_hud_ensure_init(void) {
    if (_gfx_hud_prog || _gfx_headless) return;
    const char *vs_src =
        "#version 330 core\n"
        "layout(location=0) in vec2 aPos;\n"
        "uniform vec3 uPos;\n"
        "uniform vec3 uSize;\n"
        "uniform vec3 uScreen;\n"
        "void main() {\n"
        "  vec2 px = uPos.xy + aPos * uSize.xy;\n"
        "  vec2 ndc = vec2((px.x / uScreen.x) * 2.0 - 1.0, 1.0 - (px.y / uScreen.y) * 2.0);\n"
        "  gl_Position = vec4(ndc, 0.0, 1.0);\n"
        "}\n";
    const char *fs_src =
        "#version 330 core\n"
        "uniform vec3 uColor;\n"
        "uniform float uAlpha;\n"
        "out vec4 FragColor;\n"
        "void main() { FragColor = vec4(uColor, uAlpha); }\n";
    GLuint vs = _glCreateShader(GL_VERTEX_SHADER);
    _glShaderSource(vs, 1, &vs_src, NULL);
    _glCompileShader(vs);
    GLuint fs = _glCreateShader(GL_FRAGMENT_SHADER);
    _glShaderSource(fs, 1, &fs_src, NULL);
    _glCompileShader(fs);
    _gfx_hud_prog = _glCreateProgram();
    _glAttachShader(_gfx_hud_prog, vs);
    _glAttachShader(_gfx_hud_prog, fs);
    _glLinkProgram(_gfx_hud_prog);
    _glDeleteShader(vs);
    _glDeleteShader(fs);

    float verts[12] = { 0.0f, 0.0f,  1.0f, 0.0f,  1.0f, 1.0f,  0.0f, 0.0f,  1.0f, 1.0f,  0.0f, 1.0f };
    _glGenVertexArrays(1, &_gfx_hud_vao);
    _glGenBuffers(1, &_gfx_hud_vbo);
    _glBindVertexArray(_gfx_hud_vao);
    _glBindBuffer(GL_ARRAY_BUFFER, _gfx_hud_vbo);
    _glBufferData(GL_ARRAY_BUFFER, sizeof(verts), verts, GL_STATIC_DRAW);
    _glEnableVertexAttribArray(0);
    _glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 2 * sizeof(float), (const void *)0);
    _glBindVertexArray(0);
}
#endif

void gfx_hud_rect(float x, float y, float w, float h, float r, float g, float b, float a) {
#ifdef _WIN32
    if (!_gfx_initialized || _gfx_headless) return;
    _gfx_hud_ensure_init();
    if (!_gfx_hud_prog) return;
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_CULL_FACE);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
    _glUseProgram(_gfx_hud_prog);
    _glUniform3f(_glGetUniformLocation(_gfx_hud_prog, "uPos"), x, y, 0.0f);
    _glUniform3f(_glGetUniformLocation(_gfx_hud_prog, "uSize"), w, h, 0.0f);
    _glUniform3f(_glGetUniformLocation(_gfx_hud_prog, "uScreen"), 1280.0f, 720.0f, 1.0f);
    _glUniform3f(_glGetUniformLocation(_gfx_hud_prog, "uColor"), r, g, b);
    _glUniform1f(_glGetUniformLocation(_gfx_hud_prog, "uAlpha"), a);
    _glBindVertexArray(_gfx_hud_vao);
    glDrawArrays(GL_TRIANGLES, 0, 6);
    _glBindVertexArray(0);
    glDisable(GL_BLEND);
    glEnable(GL_DEPTH_TEST);
    glEnable(GL_CULL_FACE);
#else
    (void)x; (void)y; (void)w; (void)h; (void)r; (void)g; (void)b; (void)a;
#endif
}

void gfx_hud_bar(float x, float y, float w, float h, float ratio, float r, float g, float b) {
    if (ratio < 0.0f) ratio = 0.0f;
    if (ratio > 1.0f) ratio = 1.0f;
    gfx_hud_rect(x - 2.0f, y - 2.0f, w + 4.0f, h + 4.0f, 0.04f, 0.06f, 0.10f, 0.78f);
    gfx_hud_rect(x, y, w, h, 0.12f, 0.16f, 0.24f, 0.85f);
    if (ratio > 0.001f) {
        gfx_hud_rect(x, y, w * ratio, h, r, g, b, 0.95f);
    }
}

static void _gfx_glyph5x7(char ch, uint8_t rows[7]) {
    memset(rows, 0, 7);
    if (ch >= 'a' && ch <= 'z') ch = (char)(ch - 32);
    switch (ch) {
        case '0': { uint8_t d[7]={14,17,19,21,25,17,14}; memcpy(rows,d,7); break; }
        case '1': { uint8_t d[7]={4,12,4,4,4,4,14}; memcpy(rows,d,7); break; }
        case '2': { uint8_t d[7]={14,17,1,2,4,8,31}; memcpy(rows,d,7); break; }
        case '3': { uint8_t d[7]={30,1,1,14,1,1,30}; memcpy(rows,d,7); break; }
        case '4': { uint8_t d[7]={2,6,10,18,31,2,2}; memcpy(rows,d,7); break; }
        case '5': { uint8_t d[7]={31,16,30,1,1,17,14}; memcpy(rows,d,7); break; }
        case '6': { uint8_t d[7]={14,16,30,17,17,17,14}; memcpy(rows,d,7); break; }
        case '7': { uint8_t d[7]={31,1,2,4,8,8,8}; memcpy(rows,d,7); break; }
        case '8': { uint8_t d[7]={14,17,17,14,17,17,14}; memcpy(rows,d,7); break; }
        case '9': { uint8_t d[7]={14,17,17,15,1,1,14}; memcpy(rows,d,7); break; }
        case 'A': { uint8_t d[7]={14,17,17,31,17,17,17}; memcpy(rows,d,7); break; }
        case 'B': { uint8_t d[7]={30,17,17,30,17,17,30}; memcpy(rows,d,7); break; }
        case 'C': { uint8_t d[7]={14,17,16,16,16,17,14}; memcpy(rows,d,7); break; }
        case 'D': { uint8_t d[7]={28,18,17,17,17,18,28}; memcpy(rows,d,7); break; }
        case 'E': { uint8_t d[7]={31,16,16,30,16,16,31}; memcpy(rows,d,7); break; }
        case 'F': { uint8_t d[7]={31,16,16,30,16,16,16}; memcpy(rows,d,7); break; }
        case 'G': { uint8_t d[7]={14,17,16,23,17,17,14}; memcpy(rows,d,7); break; }
        case 'H': { uint8_t d[7]={17,17,17,31,17,17,17}; memcpy(rows,d,7); break; }
        case 'I': { uint8_t d[7]={14,4,4,4,4,4,14}; memcpy(rows,d,7); break; }
        case 'J': { uint8_t d[7]={7,2,2,2,18,18,12}; memcpy(rows,d,7); break; }
        case 'K': { uint8_t d[7]={17,18,20,24,20,18,17}; memcpy(rows,d,7); break; }
        case 'L': { uint8_t d[7]={16,16,16,16,16,16,31}; memcpy(rows,d,7); break; }
        case 'M': { uint8_t d[7]={17,27,21,21,17,17,17}; memcpy(rows,d,7); break; }
        case 'N': { uint8_t d[7]={17,25,21,19,17,17,17}; memcpy(rows,d,7); break; }
        case 'O': { uint8_t d[7]={14,17,17,17,17,17,14}; memcpy(rows,d,7); break; }
        case 'P': { uint8_t d[7]={30,17,17,30,16,16,16}; memcpy(rows,d,7); break; }
        case 'Q': { uint8_t d[7]={14,17,17,17,21,18,13}; memcpy(rows,d,7); break; }
        case 'R': { uint8_t d[7]={30,17,17,30,20,18,17}; memcpy(rows,d,7); break; }
        case 'S': { uint8_t d[7]={15,16,16,14,1,1,30}; memcpy(rows,d,7); break; }
        case 'T': { uint8_t d[7]={31,4,4,4,4,4,4}; memcpy(rows,d,7); break; }
        case 'U': { uint8_t d[7]={17,17,17,17,17,17,14}; memcpy(rows,d,7); break; }
        case 'V': { uint8_t d[7]={17,17,17,17,17,10,4}; memcpy(rows,d,7); break; }
        case 'W': { uint8_t d[7]={17,17,17,21,21,27,17}; memcpy(rows,d,7); break; }
        case 'X': { uint8_t d[7]={17,17,10,4,10,17,17}; memcpy(rows,d,7); break; }
        case 'Y': { uint8_t d[7]={17,17,10,4,4,4,4}; memcpy(rows,d,7); break; }
        case 'Z': { uint8_t d[7]={31,1,2,4,8,16,31}; memcpy(rows,d,7); break; }
        case ':': { uint8_t d[7]={0,4,4,0,4,4,0}; memcpy(rows,d,7); break; }
        case '/': { uint8_t d[7]={1,1,2,4,8,16,16}; memcpy(rows,d,7); break; }
        case '!': { uint8_t d[7]={4,4,4,4,4,0,4}; memcpy(rows,d,7); break; }
        case '-': { uint8_t d[7]={0,0,0,31,0,0,0}; memcpy(rows,d,7); break; }
        case '.': { uint8_t d[7]={0,0,0,0,0,6,6}; memcpy(rows,d,7); break; }
        case '+': { uint8_t d[7]={0,4,4,31,4,4,0}; memcpy(rows,d,7); break; }
        case '(': { uint8_t d[7]={2,4,8,8,8,4,2}; memcpy(rows,d,7); break; }
        case ')': { uint8_t d[7]={8,4,2,2,2,4,8}; memcpy(rows,d,7); break; }
        case '[': { uint8_t d[7]={14,8,8,8,8,8,14}; memcpy(rows,d,7); break; }
        case ']': { uint8_t d[7]={14,2,2,2,2,2,14}; memcpy(rows,d,7); break; }
        default: break;
    }
}

void gfx_hud_text(float x, float y, float scale, float r, float g, float b, const char *text) {
#ifdef _WIN32
    if (!_gfx_initialized || _gfx_headless || !text) return;
    _gfx_hud_ensure_init();
    if (!_gfx_hud_prog) return;
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_CULL_FACE);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
    _glUseProgram(_gfx_hud_prog);
    GLint loc_pos  = _glGetUniformLocation(_gfx_hud_prog, "uPos");
    GLint loc_size = _glGetUniformLocation(_gfx_hud_prog, "uSize");
    GLint loc_scr  = _glGetUniformLocation(_gfx_hud_prog, "uScreen");
    GLint loc_col  = _glGetUniformLocation(_gfx_hud_prog, "uColor");
    GLint loc_alp  = _glGetUniformLocation(_gfx_hud_prog, "uAlpha");
    _glUniform3f(loc_scr, 1280.0f, 720.0f, 1.0f);
    _glUniform3f(loc_size, scale, scale, 0.0f);
    _glBindVertexArray(_gfx_hud_vao);
    float cx = x;
    for (const char *p = text; *p; p++) {
        if (*p == ' ') { cx += 6.0f * scale; continue; }
        uint8_t rows[7];
        _gfx_glyph5x7(*p, rows);
        for (int ry = 0; ry < 7; ry++) {
            uint8_t bits = rows[ry];
            for (int rx = 0; rx < 5; rx++) {
                if (bits & (16 >> rx)) {
                    _glUniform3f(loc_pos, cx + rx * scale + 1.0f, y + ry * scale + 1.0f, 0.0f);
                    _glUniform3f(loc_col, 0.0f, 0.0f, 0.0f);
                    _glUniform1f(loc_alp, 0.65f);
                    glDrawArrays(GL_TRIANGLES, 0, 6);
                    _glUniform3f(loc_pos, cx + rx * scale, y + ry * scale, 0.0f);
                    _glUniform3f(loc_col, r, g, b);
                    _glUniform1f(loc_alp, 1.0f);
                    glDrawArrays(GL_TRIANGLES, 0, 6);
                }
            }
        }
        cx += 6.0f * scale;
    }
    _glBindVertexArray(0);
    glDisable(GL_BLEND);
    glEnable(GL_DEPTH_TEST);
    glEnable(GL_CULL_FACE);
#else
    (void)x; (void)y; (void)scale; (void)r; (void)g; (void)b; (void)text;
#endif
}

/* ============================================================================
 * v15B Unified CPU+GPU Shader Binding & Typed Uniform Upload (Hot-Reloadable)
 * ============================================================================ */
typedef struct {
    char name[128];
    const char *vert_src;
    const char *frag_src;
    int32_t handle;
} GfxUnifiedEntry;

static GfxUnifiedEntry _gfx_unified_cache[64];
static int32_t _gfx_unified_count = 0;

int32_t gfx_use_unified_shader(const char *name, const char *vert_src, const char *frag_src) {
    if (!name || !vert_src || !frag_src) return -1;
    int32_t handle = -1;
    for (int32_t i = 0; i < _gfx_unified_count; i++) {
        if (strcmp(_gfx_unified_cache[i].name, name) == 0) {
            if (_gfx_unified_cache[i].vert_src != vert_src || _gfx_unified_cache[i].frag_src != frag_src) {
                int32_t nh = gfx_compile_shader(vert_src, frag_src);
                if (nh >= 0) {
                    if (_gfx_unified_cache[i].handle >= 0) gfx_destroy_shader(_gfx_unified_cache[i].handle);
                    _gfx_unified_cache[i].handle = nh;
                    _gfx_unified_cache[i].vert_src = vert_src;
                    _gfx_unified_cache[i].frag_src = frag_src;
                }
            }
            handle = _gfx_unified_cache[i].handle;
            break;
        }
    }
    if (handle < 0) {
        handle = gfx_compile_shader(vert_src, frag_src);
        if (handle >= 0 && _gfx_unified_count < 64) {
            GfxUnifiedEntry *e = &_gfx_unified_cache[_gfx_unified_count++];
            strncpy(e->name, name, 127);
            e->name[127] = '\0';
            e->vert_src = vert_src;
            e->frag_src = frag_src;
            e->handle = handle;
        }
    }
#ifdef _WIN32
    if (!_gfx_headless && handle >= 0 && handle < GFX_MAX_SHADERS && _gfx_shaders[handle].active && _glUseProgram) {
        _glUseProgram(_gfx_shaders[handle].program);
    }
#endif
    return handle;
}

void gfx_uniform_f32(int32_t handle, const char *uname, float v) {
#ifdef _WIN32
    if (!_gfx_headless && handle >= 0 && handle < GFX_MAX_SHADERS && _gfx_shaders[handle].active && _glUniform1f && _glGetUniformLocation) {
        GLint loc = _glGetUniformLocation(_gfx_shaders[handle].program, uname);
        if (loc >= 0) _glUniform1f(loc, v);
    }
#else
    (void)handle; (void)uname; (void)v;
#endif
}

void gfx_uniform_i32(int32_t handle, const char *uname, int32_t v) {
#ifdef _WIN32
    if (!_gfx_headless && handle >= 0 && handle < GFX_MAX_SHADERS && _gfx_shaders[handle].active && _glUniform1i && _glGetUniformLocation) {
        GLint loc = _glGetUniformLocation(_gfx_shaders[handle].program, uname);
        if (loc >= 0) _glUniform1i(loc, v);
    }
#else
    (void)handle; (void)uname; (void)v;
#endif
}

void gfx_uniform_vec2(int32_t handle, const char *uname, float x, float y) {
#ifdef _WIN32
    if (!_gfx_headless && handle >= 0 && handle < GFX_MAX_SHADERS && _gfx_shaders[handle].active && _glGetUniformLocation) {
        typedef void (APIENTRY *PFN_U2F)(GLint, GLfloat, GLfloat);
        static PFN_U2F fn_u2f = NULL;
        if (!fn_u2f) fn_u2f = (PFN_U2F)_gfx_get_proc("glUniform2f");
        if (fn_u2f) {
            GLint loc = _glGetUniformLocation(_gfx_shaders[handle].program, uname);
            if (loc >= 0) fn_u2f(loc, x, y);
        }
    }
#else
    (void)handle; (void)uname; (void)x; (void)y;
#endif
}

void gfx_uniform_vec3(int32_t handle, const char *uname, float x, float y, float z) {
#ifdef _WIN32
    if (!_gfx_headless && handle >= 0 && handle < GFX_MAX_SHADERS && _gfx_shaders[handle].active && _glUniform3f && _glGetUniformLocation) {
        GLint loc = _glGetUniformLocation(_gfx_shaders[handle].program, uname);
        if (loc >= 0) _glUniform3f(loc, x, y, z);
    }
#else
    (void)handle; (void)uname; (void)x; (void)y; (void)z;
#endif
}

void gfx_uniform_vec4(int32_t handle, const char *uname, float x, float y, float z, float w) {
#ifdef _WIN32
    if (!_gfx_headless && handle >= 0 && handle < GFX_MAX_SHADERS && _gfx_shaders[handle].active && _glGetUniformLocation) {
        typedef void (APIENTRY *PFN_U4F)(GLint, GLfloat, GLfloat, GLfloat, GLfloat);
        static PFN_U4F fn_u4f = NULL;
        if (!fn_u4f) fn_u4f = (PFN_U4F)_gfx_get_proc("glUniform4f");
        if (fn_u4f) {
            GLint loc = _glGetUniformLocation(_gfx_shaders[handle].program, uname);
            if (loc >= 0) fn_u4f(loc, x, y, z, w);
        }
    }
#else
    (void)handle; (void)uname; (void)x; (void)y; (void)z; (void)w;
#endif
}

void gfx_uniform_mat4(int32_t handle, const char *uname, const float *m16) {
#ifdef _WIN32
    if (!_gfx_headless && handle >= 0 && handle < GFX_MAX_SHADERS && _gfx_shaders[handle].active && _glUniformMatrix4fv && _glGetUniformLocation) {
        GLint loc = _glGetUniformLocation(_gfx_shaders[handle].program, uname);
        if (loc >= 0) _glUniformMatrix4fv(loc, 1, GL_FALSE, m16);
    }
#else
    (void)handle; (void)uname; (void)m16;
#endif
}

/* ============================================================================
 * v15C Live 16.6 ms (60 FPS) Frame-Budget Profiler HUD Overlay
 * ============================================================================ */
void gfx_draw_profile_hud(float frame_ms, int32_t zone_count, const char **names, const float *ms_vals) {
    if (zone_count < 0) zone_count = 0;
    if (zone_count > 8) zone_count = 8;
    float panel_h = 56.0f + (float)zone_count * 22.0f;
    float panel_x = 940.0f;
    float panel_y = 16.0f;
    float panel_w = 324.0f;
    gfx_hud_rect(panel_x, panel_y, panel_w, panel_h, 0.05f, 0.07f, 0.11f, 0.82f);
    float ratio = frame_ms / 16.6667f;
    if (ratio > 1.0f) ratio = 1.0f;
    float br = ratio < 0.72f ? 0.22f : (ratio < 1.0f ? 0.95f : 0.95f);
    float bg = ratio < 0.72f ? 0.85f : (ratio < 1.0f ? 0.75f : 0.25f);
    float bb = ratio < 0.72f ? 0.45f : 0.20f;
    char hdr[96];
    snprintf(hdr, sizeof(hdr), "FRAME %.2f / 16.6ms", frame_ms);
    gfx_hud_text(panel_x + 10.0f, panel_y + 8.0f, 1.8f, 0.95f, 0.98f, 1.0f, hdr);
    gfx_hud_bar(panel_x + 10.0f, panel_y + 28.0f, panel_w - 20.0f, 12.0f, ratio, br, bg, bb);
    for (int32_t i = 0; i < zone_count; i++) {
        float zy = panel_y + 48.0f + (float)i * 22.0f;
        float zratio = ms_vals[i] / 16.6667f;
        if (zratio > 1.0f) zratio = 1.0f;
        char zline[96];
        snprintf(zline, sizeof(zline), "%-10s %.2fms", names[i] ? names[i] : "zone", ms_vals[i]);
        gfx_hud_text(panel_x + 10.0f, zy, 1.5f, 0.82f, 0.90f, 0.98f, zline);
        gfx_hud_bar(panel_x + 195.0f, zy + 2.0f, 118.0f, 9.0f, zratio, 0.30f, 0.72f, 0.96f);
    }
}

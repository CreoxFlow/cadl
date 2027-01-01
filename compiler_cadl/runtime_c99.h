// CADL v13 Self-Hosted C99 Runtime Header (compiler_cadl/runtime_c99.h)
// Pure ISO C99 + Win32/POSIX — zero external dependencies.
#ifndef CADL_V13_RUNTIME_C99_H
#define CADL_V13_RUNTIME_C99_H

#ifdef __APPLE__
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE
#endif
#endif
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <string.h>
#include <math.h>
#include <time.h>

/* v16A: Cross-compiler MSVC / Clang / GCC / TinyCC portability & C ABI export macros */
#ifdef _MSC_VER
#pragma warning(disable: 4996)
#include <malloc.h>
#define CADL_RESTRICT __restrict
#define CADL_IVDEP __pragma(loop(ivdep))
#elif defined(__clang__)
#define CADL_RESTRICT restrict
#define CADL_IVDEP _Pragma("clang loop vectorize(enable)")
#elif defined(__GNUC__) && !defined(__TINYC__)
#define CADL_RESTRICT restrict
#define CADL_IVDEP _Pragma("GCC ivdep")
#else
#define CADL_RESTRICT
#define CADL_IVDEP
#endif

#if defined(_WIN32)
  #ifdef CADL_BUILDING_DLL
    #define CADL_EXPORT __declspec(dllexport)
  #else
    #define CADL_EXPORT
  #endif
#elif defined(__GNUC__) || defined(__clang__)
  #ifdef CADL_BUILDING_DLL
    #define CADL_EXPORT __attribute__((visibility("default")))
  #else
    #define CADL_EXPORT
  #endif
#else
  #define CADL_EXPORT
#endif

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <process.h>
#else
#include <unistd.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <dirent.h>
#endif

// --- Panic & Assertions ---
static inline void _cadl_panic(const char *msg) {
    fprintf(stderr, "CADL Panic: %s\n", msg ? msg : "assertion failed");
    exit(1);
}
static inline void cadl_assert(bool cond, const char *msg) {
    if (!cond) _cadl_panic(msg);
}

// --- Process CLI Arguments ---
static int _cadl_argc = 0;
static char **_cadl_argv = NULL;

static inline int32_t arg_count(void) { return (int32_t)_cadl_argc; }
static inline const char *arg_get(int32_t idx) {
    if (idx < 0 || idx >= _cadl_argc) return "";
    return _cadl_argv[idx] ? _cadl_argv[idx] : "";
}

// --- Arena-backed String Allocator ---
static inline char *_cadl_str_alloc(size_t n) {
    char *p = (char *)malloc(n > 0 ? n : 1);
    if (!p) _cadl_panic("out of memory");
    p[0] = '\0';
    return p;
}
static inline char *_cadl_strdup(const char *s) {
    if (!s) s = "";
    size_t n = strlen(s);
    char *p = (char *)malloc(n + 1);
    if (!p) _cadl_panic("out of memory");
    memcpy(p, s, n + 1);
    return p;
}

// --- Hashing ---
static inline uint32_t _cadl_hash_str(const char *s) {
    uint32_t h = 2166136261u;
    if (!s) return h;
    while (*s) {
        h ^= (uint8_t)(*s++);
        h *= 16777619u;
    }
    return h;
}
static inline uint32_t _cadl_hash_u64(uint64_t x) {
    x ^= x >> 33;
    x *= 0xff51afd7ed558ccdULL;
    x ^= x >> 33;
    x *= 0xc4ceb9fe1a85ec53ULL;
    x ^= x >> 33;
    return (uint32_t)(x ^ (x >> 32));
}

// --- Console Output ---
static inline void print_str(const char *s) { if (s) fputs(s, stdout); }
static inline void println_str(const char *s) { if (s) fputs(s, stdout); fputc('\n', stdout); }
static inline void print_i32(int32_t v) { printf("%d", v); }
static inline void println_i32(int32_t v) { printf("%d\n", v); }
static inline void print_i64(int64_t v) { printf("%lld", (long long)v); }
static inline void println_i64(int64_t v) { printf("%lld\n", (long long)v); }
static inline void print_f32(float v) { printf("%g", (double)v); }
static inline void println_f32(float v) { printf("%g\n", (double)v); }
static inline void print_f64(double v) { printf("%g", v); }
static inline void println_f64(double v) { printf("%g\n", v); }
static inline void print_bool(bool v) { fputs(v ? "true" : "false", stdout); }
static inline void println_bool(bool v) { fputs(v ? "true\n" : "false\n", stdout); }
static inline void eprint(const char *s) { if (s) fputs(s, stderr); }
static inline void eprintln(const char *s) { if (s) fputs(s, stderr); fputc('\n', stderr); }

// --- Builtin Vec_str ---
struct Vec_str_Data { int32_t len; int32_t cap; const char **data; };
typedef struct Vec_str_Data Vec_str_Data;
typedef Vec_str_Data *Vec_str;

static inline Vec_str Vec_str_create(void) {
    Vec_str v = (Vec_str)malloc(sizeof(Vec_str_Data));
    v->len = 0; v->cap = 8;
    v->data = (const char **)malloc((size_t)v->cap * sizeof(const char *));
    return v;
}
static inline void Vec_str_push(Vec_str v, const char *val) {
    if (v->len >= v->cap) {
        v->cap = v->cap > 0 ? v->cap * 2 : 8;
        v->data = (const char **)realloc(v->data, (size_t)v->cap * sizeof(const char *));
    }
    v->data[v->len++] = val;
}
static inline const char *Vec_str_pop(Vec_str v) {
    if (!v || v->len <= 0) _cadl_panic("pop() on empty vec<str>");
    return v->data[--v->len];
}
static inline void Vec_str_clear(Vec_str v) { if (v) v->len = 0; }
static inline void Vec_str_free(Vec_str v) {
    if (v) { free(v->data); v->data = NULL; v->len = 0; v->cap = 0; free(v); }
}
static inline const char **Vec_str_at(Vec_str v, int32_t i) {
    if (!v || i < 0 || i >= v->len) _cadl_panic("vec<str> index out of bounds");
    return &v->data[i];
}
static inline bool Vec_str_is_empty(Vec_str v) { return !v || v->len == 0; }
static inline const char *Vec_str_first(Vec_str v) { return *Vec_str_at(v, 0); }
static inline const char *Vec_str_last(Vec_str v) { return *Vec_str_at(v, v ? v->len - 1 : 0); }
static inline void Vec_str_reserve(Vec_str v, int32_t n) {
    if (!v || n <= v->cap) return;
    v->cap = n;
    v->data = (const char **)realloc(v->data, (size_t)v->cap * sizeof(const char *));
}
static inline void Vec_str_extend(Vec_str v, Vec_str o) {
    if (!v || !o || o->len <= 0) return;
    if (v->len + o->len > v->cap) {
        int32_t nc = v->cap > 0 ? v->cap : 8;
        while (nc < v->len + o->len) nc *= 2;
        Vec_str_reserve(v, nc);
    }
    memcpy(v->data + v->len, o->data, (size_t)o->len * sizeof(const char *));
    v->len += o->len;
}
static inline void Vec_str_reverse(Vec_str v) {
    if (!v || v->len <= 1) return;
    for (int32_t i = 0, j = v->len - 1; i < j; i++, j--) {
        const char *t = v->data[i]; v->data[i] = v->data[j]; v->data[j] = t;
    }
}
static inline const char *Vec_str_remove(Vec_str v, int32_t i) {
    const char *val = *Vec_str_at(v, i);
    if (i < v->len - 1) memmove(&v->data[i], &v->data[i + 1], (size_t)(v->len - 1 - i) * sizeof(const char *));
    v->len--;
    return val;
}
static inline const char *Vec_str_swap_remove(Vec_str v, int32_t i) {
    const char *val = *Vec_str_at(v, i);
    v->data[i] = v->data[--v->len];
    return val;
}

static inline Vec_str args_all(void) {
    Vec_str v = Vec_str_create();
    for (int32_t i = 0; i < _cadl_argc; i++) Vec_str_push(v, _cadl_argv[i] ? _cadl_argv[i] : "");
    return v;
}

// --- String & Conversion Primitives ---
static inline int32_t str_len(const char *s) { return s ? (int32_t)strlen(s) : 0; }
static inline bool str_eq(const char *a, const char *b) {
    if (!a) a = ""; if (!b) b = "";
    return strcmp(a, b) == 0;
}
static inline const char *str_concat(const char *a, const char *b) {
    if (!a) a = ""; if (!b) b = "";
    size_t la = strlen(a), lb = strlen(b);
    char *out = _cadl_str_alloc(la + lb + 1);
    memcpy(out, a, la);
    memcpy(out + la, b, lb + 1);
    return out;
}
static inline const char *str_slice(const char *s, int32_t start, int32_t end) {
    if (!s) return "";
    int32_t n = (int32_t)strlen(s);
    if (start < 0) start = 0;
    if (end > n) end = n;
    if (end <= start) return "";
    size_t l = (size_t)(end - start);
    char *out = _cadl_str_alloc(l + 1);
    memcpy(out, s + start, l);
    out[l] = '\0';
    return out;
}
static inline int32_t str_index_of(const char *s, const char *sub) {
    if (!s || !sub) return -1;
    const char *p = strstr(s, sub);
    return p ? (int32_t)(p - s) : -1;
}
static inline int32_t str_index_of_from(const char *s, const char *sub, int32_t start) {
    if (!s || !sub) return -1;
    int32_t n = (int32_t)strlen(s);
    if (start < 0) start = 0;
    if (start > n) return -1;
    const char *p = strstr(s + start, sub);
    return p ? (int32_t)(p - s) : -1;
}
static inline bool str_contains(const char *s, const char *sub) { return str_index_of(s, sub) >= 0; }
static inline bool str_starts_with(const char *s, const char *pre) {
    if (!s || !pre) return false;
    return strncmp(s, pre, strlen(pre)) == 0;
}
static inline bool str_ends_with(const char *s, const char *suf) {
    if (!s || !suf) return false;
    size_t ls = strlen(s), lf = strlen(suf);
    return lf <= ls && strcmp(s + ls - lf, suf) == 0;
}
static inline const char *str_trim(const char *s) {
    if (!s) return "";
    while (*s == ' ' || *s == '\t' || *s == '\n' || *s == '\r') s++;
    size_t len = strlen(s);
    while (len > 0 && (s[len - 1] == ' ' || s[len - 1] == '\t' || s[len - 1] == '\n' || s[len - 1] == '\r')) len--;
    char *out = _cadl_str_alloc(len + 1);
    memcpy(out, s, len);
    out[len] = '\0';
    return out;
}
static inline const char *str_replace(const char *s, const char *old_s, const char *new_s) {
    if (!s || !old_s || !*old_s) return s ? s : "";
    if (!new_s) new_s = "";
    size_t lo = strlen(old_s), ln = strlen(new_s);
    size_t cap = strlen(s) + 64, len = 0;
    char *buf = (char *)malloc(cap);
    const char *cur = s;
    while (*cur) {
        const char *hit = strstr(cur, old_s);
        if (!hit) {
            size_t rem = strlen(cur);
            if (len + rem + 1 > cap) { while (len + rem + 1 > cap) cap *= 2; buf = (char *)realloc(buf, cap); }
            memcpy(buf + len, cur, rem); len += rem;
            break;
        }
        size_t pre = (size_t)(hit - cur);
        if (len + pre + ln + 1 > cap) { while (len + pre + ln + 1 > cap) cap *= 2; buf = (char *)realloc(buf, cap); }
        memcpy(buf + len, cur, pre); len += pre;
        memcpy(buf + len, new_s, ln); len += ln;
        cur = hit + lo;
    }
    buf[len] = '\0';
    char *out = _cadl_str_alloc(len + 1);
    memcpy(out, buf, len + 1);
    free(buf);
    return out;
}
static inline Vec_str str_split(const char *s, const char *sep) {
    Vec_str v = Vec_str_create();
    if (!s) return v;
    if (!sep || !*sep) {
        size_t l = strlen(s);
        char *copy = _cadl_str_alloc(l + 1);
        memcpy(copy, s, l + 1);
        Vec_str_push(v, copy);
        return v;
    }
    size_t seplen = strlen(sep);
    const char *cur = s;
    for (;;) {
        const char *hit = strstr(cur, sep);
        if (!hit) {
            size_t l = strlen(cur);
            char *copy = _cadl_str_alloc(l + 1);
            memcpy(copy, cur, l + 1);
            Vec_str_push(v, copy);
            break;
        }
        size_t l = (size_t)(hit - cur);
        char *copy = _cadl_str_alloc(l + 1);
        memcpy(copy, cur, l);
        copy[l] = '\0';
        Vec_str_push(v, copy);
        cur = hit + seplen;
    }
    return v;
}
static inline const char *str_from_i32(int32_t v) {
    char *out = _cadl_str_alloc(32);
    snprintf(out, 32, "%d", v);
    return out;
}
static inline const char *str_from_i64(int64_t v) {
    char *out = _cadl_str_alloc(32);
    snprintf(out, 32, "%lld", (long long)v);
    return out;
}
static inline const char *str_from_f32(float v) {
    char *out = _cadl_str_alloc(64);
    snprintf(out, 64, "%g", (double)v);
    return out;
}
static inline int32_t str_to_i32(const char *s) { return s ? (int32_t)strtol(s, NULL, 10) : 0; }
static inline int64_t str_to_i64(const char *s) { return s ? (int64_t)strtoll(s, NULL, 10) : 0; }
static inline float str_to_f32(const char *s) { return s ? strtof(s, NULL) : 0.0f; }
static inline int32_t parse_i32(const char *s) { return str_to_i32(s); }
static inline int64_t parse_i64(const char *s) { return str_to_i64(s); }
static inline float parse_f32(const char *s) { return str_to_f32(s); }

static inline int32_t str_byte_at(const char *s, int32_t idx) {
    if (!s || idx < 0) return -1;
    size_t len = strlen(s);
    if ((size_t)idx >= len) return -1;
    return (int32_t)(unsigned char)s[idx];
}
static inline const char *str_from_byte(int32_t b) {
    char *out = _cadl_str_alloc(2);
    out[0] = (char)(b & 0xFF);
    out[1] = '\0';
    return out;
}
static inline bool char_is_alpha(int32_t b) { return (b >= 'a' && b <= 'z') || (b >= 'A' && b <= 'Z') || b == '_'; }
static inline bool char_is_digit(int32_t b) { return b >= '0' && b <= '9'; }
static inline bool char_is_alnum(int32_t b) { return char_is_alpha(b) || char_is_digit(b); }
static inline bool char_is_space(int32_t b) { return b == ' ' || b == '\t' || b == '\n' || b == '\r' || b == '\v' || b == '\f'; }
static inline bool char_is_hex(int32_t b) { return char_is_digit(b) || (b >= 'a' && b <= 'f') || (b >= 'A' && b <= 'F'); }

// --- StringBuilder (sb_*) ---
typedef struct { char *data; int32_t len; int32_t cap; } _CadlStringBuilder;
static inline void *sb_with_cap(int32_t cap) {
    if (cap < 64) cap = 64;
    _CadlStringBuilder *sb = (_CadlStringBuilder *)malloc(sizeof(_CadlStringBuilder));
    sb->cap = cap; sb->len = 0;
    sb->data = (char *)malloc((size_t)cap);
    sb->data[0] = '\0';
    return (void *)sb;
}
static inline void *sb_new(void) { return sb_with_cap(256); }
static inline void _cadl_sb_grow(_CadlStringBuilder *sb, int32_t extra) {
    if (sb->len + extra + 1 <= sb->cap) return;
    int32_t nc = sb->cap > 0 ? sb->cap : 64;
    while (nc < sb->len + extra + 1) nc *= 2;
    sb->data = (char *)realloc(sb->data, (size_t)nc);
    sb->cap = nc;
}
static inline void sb_push(void *p, const char *s) {
    if (!p || !s) return;
    _CadlStringBuilder *sb = (_CadlStringBuilder *)p;
    int32_t n = (int32_t)strlen(s);
    if (n <= 0) return;
    _cadl_sb_grow(sb, n);
    memcpy(sb->data + sb->len, s, (size_t)n);
    sb->len += n;
    sb->data[sb->len] = '\0';
}
static inline void sb_push_line(void *p, const char *s) {
    if (!p) return;
    if (s && *s) sb_push(p, s);
    _CadlStringBuilder *sb = (_CadlStringBuilder *)p;
    _cadl_sb_grow(sb, 1);
    sb->data[sb->len++] = '\n';
    sb->data[sb->len] = '\0';
}
static inline void sb_push_byte(void *p, int32_t b) {
    if (!p) return;
    _CadlStringBuilder *sb = (_CadlStringBuilder *)p;
    _cadl_sb_grow(sb, 1);
    sb->data[sb->len++] = (char)(b & 0xFF);
    sb->data[sb->len] = '\0';
}
static inline void sb_push_i32(void *p, int32_t v) { char t[32]; snprintf(t, sizeof(t), "%d", v); sb_push(p, t); }
static inline void sb_push_i64(void *p, int64_t v) { char t[32]; snprintf(t, sizeof(t), "%lld", (long long)v); sb_push(p, t); }
static inline int32_t sb_len(void *p) { return p ? ((_CadlStringBuilder *)p)->len : 0; }
static inline void sb_clear(void *p) { if (p) { _CadlStringBuilder *sb = (_CadlStringBuilder *)p; sb->len = 0; if (sb->data) sb->data[0] = '\0'; } }
static inline const char *sb_to_str(void *p) {
    if (!p) return "";
    _CadlStringBuilder *sb = (_CadlStringBuilder *)p;
    char *out = _cadl_str_alloc((size_t)sb->len + 1);
    memcpy(out, sb->data, (size_t)sb->len);
    out[sb->len] = '\0';
    return out;
}
static inline void sb_free(void *p) {
    if (!p) return;
    _CadlStringBuilder *sb = (_CadlStringBuilder *)p;
    free(sb->data); sb->data = NULL; sb->len = 0; sb->cap = 0;
    free(sb);
}

// --- Environment ---
static inline const char *env_get(const char *name) {
    if (!name || !*name) return "";
    const char *v = getenv(name);
    return v ? v : "";
}
static inline bool env_has(const char *name) { return name && *name && getenv(name) != NULL; }
static inline bool env_set(const char *name, const char *val) {
    if (!name || !*name) return false;
    if (!val) val = "";
#ifdef _WIN32
    return _putenv_s(name, val) == 0;
#else
    return setenv(name, val, 1) == 0;
#endif
}

// --- Filesystem & Path ---
static inline const char *path_join(const char *a, const char *b) {
    if (!a || !*a) return b ? b : "";
    if (!b || !*b) return a;
    size_t la = strlen(a), lb = strlen(b);
    bool sep = (a[la - 1] == '/' || a[la - 1] == '\\');
    char *out = _cadl_str_alloc(la + lb + 2);
    memcpy(out, a, la);
    size_t pos = la;
    if (!sep) out[pos++] = '/';
    memcpy(out + pos, b, lb + 1);
    return out;
}
static inline const char *path_basename(const char *p) {
    if (!p) return "";
    const char *s1 = strrchr(p, '/'), *s2 = strrchr(p, '\\');
    const char *s = (s1 > s2) ? s1 : s2;
    return s ? s + 1 : p;
}
static inline const char *path_dirname(const char *p) {
    if (!p) return ".";
    const char *s1 = strrchr(p, '/'), *s2 = strrchr(p, '\\');
    const char *s = (s1 > s2) ? s1 : s2;
    if (!s) return ".";
    if (s == p) return "/";
    size_t n = (size_t)(s - p);
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, p, n);
    out[n] = '\0';
    return out;
}
static inline const char *path_ext(const char *p) {
    const char *base = path_basename(p);
    const char *dot = strrchr(base, '.');
    return (dot && dot != base) ? dot : "";
}
static inline const char *path_stem(const char *p) {
    const char *base = path_basename(p);
    if (!base || !*base) return "";
    const char *dot = strrchr(base, '.');
    if (!dot || dot == base) return base;
    size_t n = (size_t)(dot - base);
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, base, n);
    out[n] = '\0';
    return out;
}
static inline const char *cwd(void) {
    char buf[4096];
#ifdef _WIN32
    if (!GetCurrentDirectoryA((DWORD)sizeof(buf), buf)) return "";
#else
    if (!getcwd(buf, sizeof(buf))) return "";
#endif
    size_t l = strlen(buf);
    char *out = _cadl_str_alloc(l + 1);
    memcpy(out, buf, l + 1);
    return out;
}
static inline bool path_is_abs(const char *p) {
    if (!p || !*p) return false;
    if (p[0] == '/' || p[0] == '\\') return true;
    if (((p[0] >= 'A' && p[0] <= 'Z') || (p[0] >= 'a' && p[0] <= 'z')) && p[1] == ':' && (p[2] == '/' || p[2] == '\\')) return true;
    return false;
}
static inline const char *path_normalize(const char *p) {
    if (!p || !*p) return ".";
    size_t len = strlen(p);
    char *work = (char *)malloc(len + 1);
    for (size_t i = 0; i <= len; i++) work[i] = (p[i] == '\\') ? '/' : p[i];
    bool is_abs = (work[0] == '/');
    char drive[4] = {0};
    size_t start = 0;
    if (len >= 2 && ((work[0] >= 'A' && work[0] <= 'Z') || (work[0] >= 'a' && work[0] <= 'z')) && work[1] == ':') {
        drive[0] = work[0]; drive[1] = ':'; drive[2] = '\0';
        start = 2;
        if (work[start] == '/') { is_abs = true; start++; }
    } else if (is_abs) start = 1;
    const char **parts = (const char **)malloc((len + 2) * sizeof(char *));
    int32_t np = 0;
    char *tok = work + start;
    while (*tok) {
        while (*tok == '/') tok++;
        if (!*tok) break;
        char *end = tok;
        while (*end && *end != '/') end++;
        if (*end) *end++ = '\0';
        if (strcmp(tok, ".") == 0) {}
        else if (strcmp(tok, "..") == 0) {
            if (np > 0 && strcmp(parts[np - 1], "..") != 0) np--;
            else if (!is_abs) parts[np++] = "..";
        } else parts[np++] = tok;
        tok = end;
    }
    size_t total = strlen(drive) + (is_abs ? 1 : 0) + 1;
    for (int32_t i = 0; i < np; i++) total += strlen(parts[i]) + 1;
    char *out = _cadl_str_alloc(total + 2);
    char *w = out;
    if (drive[0]) { memcpy(w, drive, 2); w += 2; }
    if (is_abs) *w++ = '/';
    for (int32_t i = 0; i < np; i++) {
        if (i > 0) *w++ = '/';
        size_t pl = strlen(parts[i]);
        memcpy(w, parts[i], pl); w += pl;
    }
    if (w == out) *w++ = '.';
    *w = '\0';
    free(parts); free(work);
    return out;
}
static inline const char *path_abs(const char *p) {
    if (!p || !*p) return cwd();
#ifdef _WIN32
    char buf[4096];
    DWORD n = GetFullPathNameA(p, (DWORD)sizeof(buf), buf, NULL);
    if (n > 0 && n < (DWORD)sizeof(buf)) {
        char *out = _cadl_str_alloc((size_t)n + 1);
        memcpy(out, buf, (size_t)n + 1);
        return out;
    }
#endif
    if (path_is_abs(p)) return path_normalize(p);
    return path_normalize(path_join(cwd(), p));
}
static inline bool file_exists(const char *path) {
    if (!path || !*path) return false;
    FILE *f = fopen(path, "rb");
    if (!f) return false;
    fclose(f);
    return true;
}
static inline bool dir_exists(const char *p) {
    if (!p || !*p) return false;
#ifdef _WIN32
    DWORD a = GetFileAttributesA(p);
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY) != 0;
#else
    struct stat st;
    return stat(p, &st) == 0 && S_ISDIR(st.st_mode);
#endif
}
static inline bool fs_is_file(const char *path) {
    if (!path || !*path) return false;
#ifdef _WIN32
    DWORD a = GetFileAttributesA(path);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
#else
    struct stat st;
    return stat(path, &st) == 0 && S_ISREG(st.st_mode);
#endif
}
static inline bool fs_is_dir(const char *path) { return dir_exists(path); }
static inline int64_t file_size(const char *path) {
    if (!path || !*path) return -1;
#ifdef _WIN32
    WIN32_FILE_ATTRIBUTE_DATA fad;
    if (!GetFileAttributesExA(path, GetFileExInfoStandard, &fad)) return -1;
    return ((int64_t)fad.nFileSizeHigh << 32) | (int64_t)fad.nFileSizeLow;
#else
    struct stat st;
    return stat(path, &st) == 0 ? (int64_t)st.st_size : -1;
#endif
}
static inline int64_t file_mtime(const char *path) {
    if (!path || !*path) return 0;
#ifdef _WIN32
    WIN32_FILE_ATTRIBUTE_DATA fad;
    if (!GetFileAttributesExA(path, GetFileExInfoStandard, &fad)) return 0;
    uint64_t ticks = ((uint64_t)fad.ftLastWriteTime.dwHighDateTime << 32) | (uint64_t)fad.ftLastWriteTime.dwLowDateTime;
    uint64_t secs = ticks / 10000000ULL;
    return secs > 11644473600ULL ? (int64_t)(secs - 11644473600ULL) : 0;
#else
    struct stat st;
    return stat(path, &st) == 0 ? (int64_t)st.st_mtime : 0;
#endif
}
static inline const char *file_read(const char *path) {
    if (!path) return "";
    FILE *f = fopen(path, "rb");
    if (!f) return "";
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    if (sz < 0) sz = 0;
    fseek(f, 0, SEEK_SET);
    char *out = _cadl_str_alloc((size_t)sz + 1);
    size_t nr = fread(out, 1, (size_t)sz, f);
    out[nr] = '\0';
    fclose(f);
    return out;
}
static inline bool file_write(const char *path, const char *content) {
    if (!path) return false;
    FILE *f = fopen(path, "wb");
    if (!f) return false;
    if (content) fwrite(content, 1, strlen(content), f);
    return fclose(f) == 0;
}
static inline bool file_delete(const char *path) { return path && remove(path) == 0; }
static inline bool file_copy(const char *src, const char *dst) {
    if (!src || !dst) return false;
    FILE *in = fopen(src, "rb"); if (!in) return false;
    FILE *out = fopen(dst, "wb"); if (!out) { fclose(in); return false; }
    char buf[8192]; size_t n; bool ok = true;
    while ((n = fread(buf, 1, sizeof(buf), in)) > 0) {
        if (fwrite(buf, 1, n, out) != n) { ok = false; break; }
    }
    fclose(in);
    if (fclose(out) != 0) ok = false;
    return ok;
}
static inline bool file_rename(const char *src, const char *dst) {
    if (!src || !dst) return false;
#ifdef _WIN32
    return MoveFileExA(src, dst, MOVEFILE_REPLACE_EXISTING) != 0;
#else
    return rename(src, dst) == 0;
#endif
}
static inline bool dir_create(const char *p) {
    if (!p || !*p) return false;
    if (dir_exists(p)) return true;
#ifdef _WIN32
    return CreateDirectoryA(p, NULL) != 0;
#else
    return mkdir(p, 0755) == 0;
#endif
}
static inline bool dir_create_all(const char *path) {
    if (!path || !*path) return false;
    if (dir_exists(path)) return true;
    size_t len = strlen(path);
    char *tmp = (char *)malloc(len + 1);
    memcpy(tmp, path, len + 1);
    for (size_t i = 1; i < len; i++) {
        if (tmp[i] == '/' || tmp[i] == '\\') {
            char saved = tmp[i]; tmp[i] = '\0';
            if (tmp[0] && !(strlen(tmp) == 2 && tmp[1] == ':')) dir_create(tmp);
            tmp[i] = saved;
        }
    }
    bool ok = dir_create(tmp);
    free(tmp);
    return ok || dir_exists(path);
}
static inline bool dir_delete(const char *path) {
    if (!path || !*path) return false;
#ifdef _WIN32
    return RemoveDirectoryA(path) != 0;
#else
    return rmdir(path) == 0;
#endif
}
static inline Vec_str dir_list(const char *p) {
    Vec_str v = Vec_str_create();
    if (!p || !*p) return v;
#ifdef _WIN32
    const char *pat = path_join(p, "*");
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(pat, &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            if (strcmp(fd.cFileName, ".") != 0 && strcmp(fd.cFileName, "..") != 0) {
                size_t l = strlen(fd.cFileName);
                char *copy = _cadl_str_alloc(l + 1);
                memcpy(copy, fd.cFileName, l + 1);
                Vec_str_push(v, copy);
            }
        } while (FindNextFileA(h, &fd));
        FindClose(h);
    }
#else
    DIR *d = opendir(p);
    if (d) {
        struct dirent *ent;
        while ((ent = readdir(d)) != NULL) {
            if (strcmp(ent->d_name, ".") != 0 && strcmp(ent->d_name, "..") != 0) {
                size_t l = strlen(ent->d_name);
                char *copy = _cadl_str_alloc(l + 1);
                memcpy(copy, ent->d_name, l + 1);
                Vec_str_push(v, copy);
            }
        }
        closedir(d);
    }
#endif
    return v;
}
static inline const char *fs_temp_dir(void) {
#ifdef _WIN32
    const char *t = getenv("TEMP");
    if (!t || !*t) t = getenv("TMP");
    if (!t || !*t) t = ".";
#else
    const char *t = getenv("TMPDIR");
    if (!t || !*t) t = "/tmp";
#endif
    size_t l = strlen(t);
    while (l > 1 && (t[l - 1] == '/' || t[l - 1] == '\\')) l--;
    char *out = _cadl_str_alloc(l + 1);
    memcpy(out, t, l); out[l] = '\0';
    return out;
}

// --- Process Execution ---
static inline const char *which(const char *exe) {
    if (!exe || !*exe) return "";
    if (strchr(exe, '/') || strchr(exe, '\\')) return fs_is_file(exe) ? path_abs(exe) : "";
    const char *pe = getenv("PATH");
    if (!pe || !*pe) return "";
#ifdef _WIN32
    const char sep = ';';
#else
    const char sep = ':';
#endif
    const char *cur = pe;
    while (*cur) {
        const char *end = strchr(cur, sep);
        size_t dl = end ? (size_t)(end - cur) : strlen(cur);
        if (dl > 0) {
            char *dir = (char *)malloc(dl + 1);
            memcpy(dir, cur, dl); dir[dl] = '\0';
            const char *cand = path_join(dir, exe);
            if (fs_is_file(cand)) { free(dir); return cand; }
#ifdef _WIN32
            const char *ce = str_concat(cand, ".exe");
            if (fs_is_file(ce)) { free(dir); return ce; }
            const char *cc = str_concat(cand, ".cmd");
            if (fs_is_file(cc)) { free(dir); return cc; }
            const char *cb = str_concat(cand, ".bat");
            if (fs_is_file(cb)) { free(dir); return cb; }
#endif
            free(dir);
        }
        if (!end) break;
        cur = end + 1;
    }
    return "";
}
static inline int32_t proc_run(const char *cmd) {
    if (!cmd || !*cmd) return -1;
#ifdef __EMSCRIPTEN__
    (void)cmd;
    return -1;
#else
    int rc = system(cmd);
    if (rc < 0) return -1;
#ifdef _WIN32
    return (int32_t)rc;
#else
    return ((rc & 0x7f) == 0) ? (int32_t)((rc >> 8) & 0xff) : (int32_t)rc;
#endif
#endif
}
static inline const char *proc_exec(const char *cmd) {
    if (!cmd || !*cmd) return "";
#ifdef __EMSCRIPTEN__
    (void)cmd;
    return "";
#else
#ifdef _WIN32
    FILE *fp = _popen(cmd, "r");
#else
    FILE *fp = popen(cmd, "r");
#endif
    if (!fp) return "";
    size_t cap = 4096, len = 0;
    char *buf = (char *)malloc(cap);
    char chunk[1024]; size_t n;
    while ((n = fread(chunk, 1, sizeof(chunk), fp)) > 0) {
        if (len + n + 1 > cap) { while (len + n + 1 > cap) cap *= 2; buf = (char *)realloc(buf, cap); }
        memcpy(buf + len, chunk, n); len += n;
    }
#ifdef _WIN32
    _pclose(fp);
#else
    pclose(fp);
#endif
    char *out = _cadl_str_alloc(len + 1);
    memcpy(out, buf, len); out[len] = '\0';
    free(buf);
    return out;
#endif
}
static inline int32_t proc_exec_args(Vec_str args) {
    if (!args || args->len <= 0) return -1;
    size_t cap = 256, len = 0;
    char *cmd = (char *)malloc(cap);
    cmd[0] = '\0';
    for (int32_t i = 0; i < args->len; i++) {
        const char *a = args->data[i] ? args->data[i] : "";
        size_t alen = strlen(a), need = len + alen * 2 + 8;
        if (need > cap) { while (need > cap) cap *= 2; cmd = (char *)realloc(cmd, cap); }
        if (i > 0) cmd[len++] = ' ';
        bool q = (alen == 0);
        for (size_t j = 0; j < alen; j++) {
            if (a[j] == ' ' || a[j] == '\t' || a[j] == '"' || a[j] == '\'' || a[j] == ';' || a[j] == '&' || a[j] == '|') { q = true; break; }
        }
        if (q) cmd[len++] = '"';
        for (size_t j = 0; j < alen; j++) {
            if (a[j] == '"') { cmd[len++] = '\\'; cmd[len++] = '"'; }
            else cmd[len++] = a[j];
        }
        if (q) cmd[len++] = '"';
        cmd[len] = '\0';
    }
#ifdef _WIN32
    int32_t rc;
    if (cmd[0] == '"') {
        char *wrapped = (char *)malloc(len + 3);
        wrapped[0] = '"';
        memcpy(wrapped + 1, cmd, len);
        wrapped[len + 1] = '"';
        wrapped[len + 2] = '\0';
        rc = proc_run(wrapped);
        free(wrapped);
    } else {
        rc = proc_run(cmd);
    }
#else
    int32_t rc = proc_run(cmd);
#endif
    free(cmd);
    return rc;
}


// ============================================================================
// CADL v15A: Monotonic Timers, Aligned SoA Allocator & First-Class Game Math
// ============================================================================
#include <math.h>
#include <time.h>

static inline int64_t time_us(void) {
#ifdef _WIN32
    static LARGE_INTEGER _cadl_qpf = {0};
    if (_cadl_qpf.QuadPart == 0) QueryPerformanceFrequency(&_cadl_qpf);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return (int64_t)((now.QuadPart * 1000000LL) / _cadl_qpf.QuadPart);
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000LL + (int64_t)(ts.tv_nsec / 1000LL);
#endif
}

static inline int64_t time_ms(void) {
    return time_us() / 1000LL;
}

static inline float time_now(void) {
    static int64_t _cadl_t0 = 0;
    int64_t cur = time_us();
    if (_cadl_t0 == 0) _cadl_t0 = cur;
    return (float)((double)(cur - _cadl_t0) * 1e-6);
}

static inline void *cadl_aligned_alloc(size_t bytes) {
    if (bytes == 0) bytes = 32;
    size_t padded = (bytes + 31u) & ~(size_t)31u;
#if defined(_WIN32) && !defined(__TINYC__)
    return _aligned_malloc(padded, 32);
#elif !defined(_WIN32) && !defined(__TINYC__)
    void *ptr = NULL;
    if (posix_memalign(&ptr, 32, padded) != 0) return malloc(padded);
    return ptr;
#else
    return malloc(padded);
#endif
}

static inline void cadl_aligned_free(void *ptr) {
    if (!ptr) return;
#if defined(_WIN32) && !defined(__TINYC__)
    _aligned_free(ptr);
#else
    free(ptr);
#endif
}

static inline void *cadl_aligned_realloc(void *old_ptr, size_t old_bytes, size_t new_bytes) {
    void *np = cadl_aligned_alloc(new_bytes);
    if (old_ptr && old_bytes > 0) {
        size_t cp = old_bytes < new_bytes ? old_bytes : new_bytes;
        memcpy(np, old_ptr, cp);
        cadl_aligned_free(old_ptr);
    }
    return np;
}

// --- First-Class Game Math Types ---
#ifndef CADL_MATH_TYPES_DEFINED
#define CADL_MATH_TYPES_DEFINED
typedef struct { float x, y; } cadl_vec2;
typedef struct { float x, y, z; } cadl_vec3;
typedef struct { float x, y, z, w; } cadl_vec4;
typedef struct { float x, y, z, w; } cadl_quat;
typedef struct { float m[16]; } cadl_mat4;
#endif

static inline cadl_vec2 vec2(float x, float y) { cadl_vec2 v = {x, y}; return v; }
static inline cadl_vec3 vec3(float x, float y, float z) { cadl_vec3 v = {x, y, z}; return v; }
static inline cadl_vec4 vec4(float x, float y, float z, float w) { cadl_vec4 v = {x, y, z, w}; return v; }
static inline cadl_quat quat(float x, float y, float z, float w) { cadl_quat q = {x, y, z, w}; return q; }

// vec2 ops
static inline cadl_vec2 cadl_vec2_add(cadl_vec2 a, cadl_vec2 b) { return vec2(a.x + b.x, a.y + b.y); }
static inline cadl_vec2 cadl_vec2_sub(cadl_vec2 a, cadl_vec2 b) { return vec2(a.x - b.x, a.y - b.y); }
static inline cadl_vec2 cadl_vec2_mul(cadl_vec2 a, cadl_vec2 b) { return vec2(a.x * b.x, a.y * b.y); }
static inline cadl_vec2 cadl_vec2_div(cadl_vec2 a, cadl_vec2 b) { return vec2(a.x / b.x, a.y / b.y); }
static inline cadl_vec2 cadl_vec2_scale(cadl_vec2 a, float s) { return vec2(a.x * s, a.y * s); }
static inline cadl_vec2 cadl_vec2_rscale(float s, cadl_vec2 a) { return vec2(s * a.x, s * a.y); }
static inline cadl_vec2 cadl_vec2_div_s(cadl_vec2 a, float s) { float inv = 1.0f / s; return vec2(a.x * inv, a.y * inv); }
static inline cadl_vec2 cadl_vec2_neg(cadl_vec2 a) { return vec2(-a.x, -a.y); }
static inline float cadl_dot_vec2(cadl_vec2 a, cadl_vec2 b) { return a.x * b.x + a.y * b.y; }
static inline float cadl_length_sq_vec2(cadl_vec2 a) { return a.x * a.x + a.y * a.y; }
static inline float cadl_length_vec2(cadl_vec2 a) { return sqrtf(a.x * a.x + a.y * a.y); }
static inline float cadl_distance_vec2(cadl_vec2 a, cadl_vec2 b) { return cadl_length_vec2(cadl_vec2_sub(a, b)); }
static inline cadl_vec2 cadl_normalize_vec2(cadl_vec2 a) {
    float l = cadl_length_vec2(a);
    return l > 1e-8f ? cadl_vec2_scale(a, 1.0f / l) : vec2(0.0f, 0.0f);
}
static inline cadl_vec2 cadl_lerp_vec2(cadl_vec2 a, cadl_vec2 b, float t) {
    return vec2(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t);
}

// vec3 ops
static inline cadl_vec3 cadl_vec3_add(cadl_vec3 a, cadl_vec3 b) { return vec3(a.x + b.x, a.y + b.y, a.z + b.z); }
static inline cadl_vec3 cadl_vec3_sub(cadl_vec3 a, cadl_vec3 b) { return vec3(a.x - b.x, a.y - b.y, a.z - b.z); }
static inline cadl_vec3 cadl_vec3_mul(cadl_vec3 a, cadl_vec3 b) { return vec3(a.x * b.x, a.y * b.y, a.z * b.z); }
static inline cadl_vec3 cadl_vec3_div(cadl_vec3 a, cadl_vec3 b) { return vec3(a.x / b.x, a.y / b.y, a.z / b.z); }
static inline cadl_vec3 cadl_vec3_scale(cadl_vec3 a, float s) { return vec3(a.x * s, a.y * s, a.z * s); }
static inline cadl_vec3 cadl_vec3_rscale(float s, cadl_vec3 a) { return vec3(s * a.x, s * a.y, s * a.z); }
static inline cadl_vec3 cadl_vec3_div_s(cadl_vec3 a, float s) { float inv = 1.0f / s; return vec3(a.x * inv, a.y * inv, a.z * inv); }
static inline cadl_vec3 cadl_vec3_neg(cadl_vec3 a) { return vec3(-a.x, -a.y, -a.z); }
static inline float cadl_dot_vec3(cadl_vec3 a, cadl_vec3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
static inline cadl_vec3 cadl_cross_vec3(cadl_vec3 a, cadl_vec3 b) {
    return vec3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x);
}
static inline float cadl_length_sq_vec3(cadl_vec3 a) { return a.x * a.x + a.y * a.y + a.z * a.z; }
static inline float cadl_length_vec3(cadl_vec3 a) { return sqrtf(a.x * a.x + a.y * a.y + a.z * a.z); }
static inline float cadl_distance_vec3(cadl_vec3 a, cadl_vec3 b) { return cadl_length_vec3(cadl_vec3_sub(a, b)); }
static inline cadl_vec3 cadl_normalize_vec3(cadl_vec3 a) {
    float l = cadl_length_vec3(a);
    return l > 1e-8f ? cadl_vec3_scale(a, 1.0f / l) : vec3(0.0f, 0.0f, 0.0f);
}
static inline cadl_vec3 cadl_lerp_vec3(cadl_vec3 a, cadl_vec3 b, float t) {
    return vec3(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z + (b.z - a.z) * t);
}

// vec4 ops
static inline cadl_vec4 cadl_vec4_add(cadl_vec4 a, cadl_vec4 b) { return vec4(a.x + b.x, a.y + b.y, a.z + b.z, a.w + b.w); }
static inline cadl_vec4 cadl_vec4_sub(cadl_vec4 a, cadl_vec4 b) { return vec4(a.x - b.x, a.y - b.y, a.z - b.z, a.w - b.w); }
static inline cadl_vec4 cadl_vec4_mul(cadl_vec4 a, cadl_vec4 b) { return vec4(a.x * b.x, a.y * b.y, a.z * b.z, a.w * b.w); }
static inline cadl_vec4 cadl_vec4_div(cadl_vec4 a, cadl_vec4 b) { return vec4(a.x / b.x, a.y / b.y, a.z / b.z, a.w / b.w); }
static inline cadl_vec4 cadl_vec4_scale(cadl_vec4 a, float s) { return vec4(a.x * s, a.y * s, a.z * s, a.w * s); }
static inline cadl_vec4 cadl_vec4_rscale(float s, cadl_vec4 a) { return vec4(s * a.x, s * a.y, s * a.z, s * a.w); }
static inline cadl_vec4 cadl_vec4_div_s(cadl_vec4 a, float s) { float inv = 1.0f / s; return vec4(a.x * inv, a.y * inv, a.z * inv, a.w * inv); }
static inline cadl_vec4 cadl_vec4_neg(cadl_vec4 a) { return vec4(-a.x, -a.y, -a.z, -a.w); }
static inline float cadl_dot_vec4(cadl_vec4 a, cadl_vec4 b) { return a.x * b.x + a.y * b.y + a.z * b.z + a.w * b.w; }
static inline float cadl_length_sq_vec4(cadl_vec4 a) { return a.x * a.x + a.y * a.y + a.z * a.z + a.w * a.w; }
static inline float cadl_length_vec4(cadl_vec4 a) { return sqrtf(cadl_length_sq_vec4(a)); }
static inline float cadl_distance_vec4(cadl_vec4 a, cadl_vec4 b) { return cadl_length_vec4(cadl_vec4_sub(a, b)); }
static inline cadl_vec4 cadl_normalize_vec4(cadl_vec4 a) {
    float l = cadl_length_vec4(a);
    return l > 1e-8f ? cadl_vec4_scale(a, 1.0f / l) : vec4(0.0f, 0.0f, 0.0f, 0.0f);
}
static inline cadl_vec4 cadl_lerp_vec4(cadl_vec4 a, cadl_vec4 b, float t) {
    return vec4(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z + (b.z - a.z) * t, a.w + (b.w - a.w) * t);
}

// scalar lerp & clamp
static inline float cadl_lerp_f32(float a, float b, float t) { return a + (b - a) * t; }
static inline float cadl_clamp_f32(float x, float lo, float hi) { return x < lo ? lo : (x > hi ? hi : x); }

// quat ops
static inline cadl_quat quat_identity(void) { return quat(0.0f, 0.0f, 0.0f, 1.0f); }
static inline cadl_quat quat_from_axis_angle(cadl_vec3 axis, float rad) {
    cadl_vec3 n = cadl_normalize_vec3(axis);
    float half = rad * 0.5f;
    float s = sinf(half);
    return quat(n.x * s, n.y * s, n.z * s, cosf(half));
}
static inline cadl_quat cadl_normalize_quat(cadl_quat q) {
    float l = sqrtf(q.x*q.x + q.y*q.y + q.z*q.z + q.w*q.w);
    if (l <= 1e-8f) return quat_identity();
    float inv = 1.0f / l;
    return quat(q.x * inv, q.y * inv, q.z * inv, q.w * inv);
}
static inline cadl_quat cadl_quat_mul(cadl_quat a, cadl_quat b) {
    return quat(
        a.w*b.x + a.x*b.w + a.y*b.z - a.z*b.y,
        a.w*b.y - a.x*b.z + a.y*b.w + a.z*b.x,
        a.w*b.z + a.x*b.y - a.y*b.x + a.z*b.w,
        a.w*b.w - a.x*b.x - a.y*b.y - a.z*b.z
    );
}
static inline cadl_vec3 cadl_quat_rotate_vec3(cadl_quat q, cadl_vec3 v) {
    cadl_vec3 u = vec3(q.x, q.y, q.z);
    cadl_vec3 t = cadl_vec3_scale(cadl_cross_vec3(u, v), 2.0f);
    return cadl_vec3_add(cadl_vec3_add(v, cadl_vec3_scale(t, q.w)), cadl_cross_vec3(u, t));
}
static inline cadl_quat cadl_lerp_quat(cadl_quat a, cadl_quat b, float t) {
    return cadl_normalize_quat(quat(a.x + (b.x - a.x)*t, a.y + (b.y - a.y)*t, a.z + (b.z - a.z)*t, a.w + (b.w - a.w)*t));
}

// mat4 ops (column-major OpenGL convention)
static inline cadl_mat4 mat4_identity(void) {
    cadl_mat4 r; memset(&r, 0, sizeof(r));
    r.m[0] = 1.0f; r.m[5] = 1.0f; r.m[10] = 1.0f; r.m[15] = 1.0f;
    return r;
}
static inline cadl_mat4 mat4_translate(cadl_vec3 v) {
    cadl_mat4 r = mat4_identity();
    r.m[12] = v.x; r.m[13] = v.y; r.m[14] = v.z;
    return r;
}
static inline cadl_mat4 mat4_scale(cadl_vec3 v) {
    cadl_mat4 r = mat4_identity();
    r.m[0] = v.x; r.m[5] = v.y; r.m[10] = v.z;
    return r;
}
static inline cadl_mat4 mat4_rotate_y(float rad) {
    cadl_mat4 r = mat4_identity();
    float c = cosf(rad), s = sinf(rad);
    r.m[0] = c; r.m[2] = -s; r.m[8] = s; r.m[10] = c;
    return r;
}
static inline cadl_mat4 mat4_perspective(float fov_rad, float aspect, float near_z, float far_z) {
    cadl_mat4 r; memset(&r, 0, sizeof(r));
    float f = 1.0f / tanf(fov_rad * 0.5f);
    r.m[0] = f / aspect;
    r.m[5] = f;
    r.m[10] = (far_z + near_z) / (near_z - far_z);
    r.m[11] = -1.0f;
    r.m[14] = (2.0f * far_z * near_z) / (near_z - far_z);
    return r;
}
static inline cadl_mat4 cadl_mat4_mul(cadl_mat4 a, cadl_mat4 b) {
    cadl_mat4 r;
    for (int col = 0; col < 4; col++) {
        for (int row = 0; row < 4; row++) {
            r.m[col*4 + row] =
                a.m[0*4 + row] * b.m[col*4 + 0] +
                a.m[1*4 + row] * b.m[col*4 + 1] +
                a.m[2*4 + row] * b.m[col*4 + 2] +
                a.m[3*4 + row] * b.m[col*4 + 3];
        }
    }
    return r;
}
static inline cadl_vec4 cadl_mat4_mul_vec4(cadl_mat4 a, cadl_vec4 v) {
    return vec4(
        a.m[0]*v.x + a.m[4]*v.y + a.m[8]*v.z  + a.m[12]*v.w,
        a.m[1]*v.x + a.m[5]*v.y + a.m[9]*v.z  + a.m[13]*v.w,
        a.m[2]*v.x + a.m[6]*v.y + a.m[10]*v.z + a.m[14]*v.w,
        a.m[3]*v.x + a.m[7]*v.y + a.m[11]*v.z + a.m[15]*v.w
    );
}

// print / println for math types
static inline void print_vec2(cadl_vec2 v) { printf("vec2(%.4g, %.4g)", v.x, v.y); }
static inline void println_vec2(cadl_vec2 v) { printf("vec2(%.4g, %.4g)\n", v.x, v.y); }
static inline void print_vec3(cadl_vec3 v) { printf("vec3(%.4g, %.4g, %.4g)", v.x, v.y, v.z); }
static inline void println_vec3(cadl_vec3 v) { printf("vec3(%.4g, %.4g, %.4g)\n", v.x, v.y, v.z); }
static inline void print_vec4(cadl_vec4 v) { printf("vec4(%.4g, %.4g, %.4g, %.4g)", v.x, v.y, v.z, v.w); }
static inline void println_vec4(cadl_vec4 v) { printf("vec4(%.4g, %.4g, %.4g, %.4g)\n", v.x, v.y, v.z, v.w); }
static inline void print_quat(cadl_quat q) { printf("quat(%.4g, %.4g, %.4g, %.4g)", q.x, q.y, q.z, q.w); }
static inline void println_quat(cadl_quat q) { printf("quat(%.4g, %.4g, %.4g, %.4g)\n", q.x, q.y, q.z, q.w); }


// --- CADL v15B Unified CPU+GPU Shader Runtime Hooks ---
// When cadl-gfx is linked (CADL_GFX_H included), delegates directly to live OpenGL 3.3 / WebGL2
// shader compilation + hot-reload cache + glUniform*. In standalone/headless builds, caches
// compiled shader entries and tracks typed uniform uploads for deterministic testing.
#ifndef CADL_GFX_UNIFIED_SHADERS_DEFINED
#define CADL_GFX_UNIFIED_SHADERS_DEFINED
typedef struct {
    const char *name;
    const char *vert_src;
    const char *frag_src;
    int32_t handle;
    int32_t reload_count;
} _CadlUnifiedShaderSlot;

static _CadlUnifiedShaderSlot _cadl_shader_slots[64];
static int32_t _cadl_shader_slot_count = 0;
static int32_t _cadl_shader_uniform_uploads = 0;
static const char *_cadl_last_shader_name = "";

static inline int32_t cadl_gfx_use_unified_shader(const char *name, const char *vert_src, const char *frag_src) {
    _cadl_last_shader_name = name ? name : "";
#ifdef CADL_GFX_H
    return gfx_use_unified_shader(name, vert_src, frag_src);
#else
    for (int32_t i = 0; i < _cadl_shader_slot_count; i++) {
        if (strcmp(_cadl_shader_slots[i].name, name) == 0) {
            if (_cadl_shader_slots[i].vert_src != vert_src || _cadl_shader_slots[i].frag_src != frag_src) {
                _cadl_shader_slots[i].vert_src = vert_src;
                _cadl_shader_slots[i].frag_src = frag_src;
                _cadl_shader_slots[i].reload_count++;
            }
            return _cadl_shader_slots[i].handle;
        }
    }
    if (_cadl_shader_slot_count < 64) {
        int32_t idx = _cadl_shader_slot_count++;
        _cadl_shader_slots[idx].name = name;
        _cadl_shader_slots[idx].vert_src = vert_src;
        _cadl_shader_slots[idx].frag_src = frag_src;
        _cadl_shader_slots[idx].handle = idx + 1;
        _cadl_shader_slots[idx].reload_count = 0;
        return idx + 1;
    }
    return 0;
#endif
}

static inline void cadl_gfx_uniform_f32(int32_t prog, const char *uname, float v) {
    _cadl_shader_uniform_uploads++;
#ifdef CADL_GFX_H
    gfx_uniform_f32(prog, uname, v);
#else
    (void)prog; (void)uname; (void)v;
#endif
}
static inline void cadl_gfx_uniform_i32(int32_t prog, const char *uname, int32_t v) {
    _cadl_shader_uniform_uploads++;
#ifdef CADL_GFX_H
    gfx_uniform_i32(prog, uname, v);
#else
    (void)prog; (void)uname; (void)v;
#endif
}
static inline void cadl_gfx_uniform_vec2(int32_t prog, const char *uname, cadl_vec2 v) {
    _cadl_shader_uniform_uploads++;
#ifdef CADL_GFX_H
    gfx_uniform_vec2(prog, uname, v.x, v.y);
#else
    (void)prog; (void)uname; (void)v;
#endif
}
static inline void cadl_gfx_uniform_vec3(int32_t prog, const char *uname, cadl_vec3 v) {
    _cadl_shader_uniform_uploads++;
#ifdef CADL_GFX_H
    gfx_uniform_vec3(prog, uname, v.x, v.y, v.z);
#else
    (void)prog; (void)uname; (void)v;
#endif
}
static inline void cadl_gfx_uniform_vec4(int32_t prog, const char *uname, cadl_vec4 v) {
    _cadl_shader_uniform_uploads++;
#ifdef CADL_GFX_H
    gfx_uniform_vec4(prog, uname, v.x, v.y, v.z, v.w);
#else
    (void)prog; (void)uname; (void)v;
#endif
}
static inline void cadl_gfx_uniform_mat4(int32_t prog, const char *uname, cadl_mat4 m) {
    _cadl_shader_uniform_uploads++;
#ifdef CADL_GFX_H
    gfx_uniform_mat4(prog, uname, m.m);
#else
    (void)prog; (void)uname; (void)m;
#endif
}
static inline int32_t shader_uniform_uploads(void) { return _cadl_shader_uniform_uploads; }
static inline const char *shader_last_bound(void) { return _cadl_last_shader_name; }
#endif


// --- CADL v15C: @persist Field-Tagged Binary Serialization, Time-Travel Ring Buffer & Profiler ---
#define CADL_PERSIST_MAGIC 0x314C5043u /* "CPL1" */
#define CADL_PTAG_I32  1u
#define CADL_PTAG_I64  2u
#define CADL_PTAG_F32  3u
#define CADL_PTAG_F64  4u
#define CADL_PTAG_BOOL 5u
#define CADL_PTAG_VEC2 6u
#define CADL_PTAG_VEC3 7u
#define CADL_PTAG_VEC4 8u
#define CADL_PTAG_QUAT 9u
#define CADL_PTAG_MAT4 10u
#define CADL_PTAG_STR  11u

static inline uint32_t cadl_fnv1a(const char *s) {
    uint32_t h = 2166136261u;
    if (!s) return h;
    while (*s) {
        h ^= (uint8_t)(*s++);
        h *= 16777619u;
    }
    return h;
}

typedef struct {
    uint8_t *data;
    int32_t len;
    int32_t cap;
} CadlPersistBuf;

static inline void cadl_pbuf_init(CadlPersistBuf *b) {
    b->cap = 256;
    b->len = 0;
    b->data = (uint8_t*)malloc((size_t)b->cap);
}

static inline void cadl_pbuf_reserve(CadlPersistBuf *b, int32_t extra) {
    if (b->len + extra <= b->cap) return;
    int32_t nc = b->cap ? b->cap * 2 : 256;
    while (nc < b->len + extra) nc *= 2;
    b->data = (uint8_t*)realloc(b->data, (size_t)nc);
    b->cap = nc;
}

static inline void cadl_pbuf_write_raw(CadlPersistBuf *b, const void *src, int32_t sz) {
    if (sz <= 0) return;
    cadl_pbuf_reserve(b, sz);
    memcpy(b->data + b->len, src, (size_t)sz);
    b->len += sz;
}

static inline void cadl_pbuf_write_header(CadlPersistBuf *b, uint32_t field_count) {
    uint32_t magic = CADL_PERSIST_MAGIC;
    cadl_pbuf_write_raw(b, &magic, 4);
    cadl_pbuf_write_raw(b, &field_count, 4);
}

static inline void cadl_pbuf_write_field(CadlPersistBuf *b, const char *name, uint8_t tag, const void *val, uint32_t sz) {
    uint32_t h = cadl_fnv1a(name);
    cadl_pbuf_write_raw(b, &h, 4);
    cadl_pbuf_write_raw(b, &tag, 1);
    cadl_pbuf_write_raw(b, &sz, 4);
    cadl_pbuf_write_raw(b, val, (int32_t)sz);
}

static inline void cadl_pbuf_write_str_field(CadlPersistBuf *b, const char *name, const char *s) {
    const char *src = s ? s : "";
    uint32_t slen = (uint32_t)strlen(src);
    cadl_pbuf_write_field(b, name, CADL_PTAG_STR, src, slen);
}

static inline bool cadl_pbuf_save_file(const CadlPersistBuf *b, const char *path) {
    FILE *f = fopen(path, "wb");
    if (!f) return false;
    size_t w = fwrite(b->data, 1, (size_t)b->len, f);
    fclose(f);
    return (int32_t)w == b->len;
}

static inline uint8_t *cadl_pbuf_load_file(const char *path, int32_t *out_len) {
    *out_len = 0;
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0) { fclose(f); return NULL; }
    uint8_t *buf = (uint8_t*)malloc((size_t)sz);
    if (!buf) { fclose(f); return NULL; }
    size_t r = fread(buf, 1, (size_t)sz, f);
    fclose(f);
    *out_len = (int32_t)r;
    return buf;
}

#define CADL_PERSIST_RING_CAP 256
typedef struct {
    uint8_t *blobs[CADL_PERSIST_RING_CAP];
    int32_t lens[CADL_PERSIST_RING_CAP];
    int32_t head;  /* next write slot */
    int32_t count; /* active snapshots <= CAP */
} CadlPersistRing;

static inline int32_t cadl_pring_push(CadlPersistRing *r, uint8_t *blob, int32_t len) {
    if (r->blobs[r->head]) free(r->blobs[r->head]);
    r->blobs[r->head] = blob;
    r->lens[r->head] = len;
    r->head = (r->head + 1) % CADL_PERSIST_RING_CAP;
    if (r->count < CADL_PERSIST_RING_CAP) r->count++;
    return r->count;
}

static inline const uint8_t *cadl_pring_rewind(CadlPersistRing *r, int32_t steps, int32_t *out_len) {
    if (r->count <= 0) { *out_len = 0; return NULL; }
    if (steps < 1) steps = 1;
    if (steps > r->count) steps = r->count;
    int32_t idx = (r->head - steps + CADL_PERSIST_RING_CAP) % CADL_PERSIST_RING_CAP;
    /* Drop future snapshots after rewind point so new frames branch cleanly */
    int32_t keep = r->count - steps + 1;
    r->head = (idx + 1) % CADL_PERSIST_RING_CAP;
    r->count = keep;
    *out_len = r->lens[idx];
    return r->blobs[idx];
}

static inline void cadl_pring_clear(CadlPersistRing *r) {
    for (int32_t i = 0; i < CADL_PERSIST_RING_CAP; i++) {
        if (r->blobs[i]) { free(r->blobs[i]); r->blobs[i] = NULL; r->lens[i] = 0; }
    }
    r->head = 0;
    r->count = 0;
}

// --- CADL v15C: Built-in Frame & Zone Profiler (16.6 ms / 60 FPS Budget) ---
#define CADL_PROF_MAX_ZONES 32
typedef struct {
    const char *name;
    int64_t start_us;
    int64_t total_us;
    int64_t last_us;
    int64_t max_us;
    int32_t calls;
} CadlProfZone;

static CadlProfZone _cadl_prof_zones[CADL_PROF_MAX_ZONES];
static int32_t _cadl_prof_zone_count = 0;
static int64_t _cadl_prof_frame_start = 0;
static int64_t _cadl_prof_frame_last_us = 0;
static int64_t _cadl_prof_frame_total_us = 0;
static int64_t _cadl_prof_frame_max_us = 0;
static int32_t _cadl_prof_frames = 0;

static inline int32_t _cadl_prof_find_zone(const char *name) {
    for (int32_t i = 0; i < _cadl_prof_zone_count; i++) {
        if (strcmp(_cadl_prof_zones[i].name, name) == 0) return i;
    }
    if (_cadl_prof_zone_count < CADL_PROF_MAX_ZONES) {
        int32_t idx = _cadl_prof_zone_count++;
        _cadl_prof_zones[idx].name = name;
        _cadl_prof_zones[idx].start_us = 0;
        _cadl_prof_zones[idx].total_us = 0;
        _cadl_prof_zones[idx].last_us = 0;
        _cadl_prof_zones[idx].max_us = 0;
        _cadl_prof_zones[idx].calls = 0;
        return idx;
    }
    return -1;
}

static inline void profile_frame_begin(void) {
    _cadl_prof_frame_start = time_us();
}

static inline void profile_frame_end(void) {
    if (_cadl_prof_frame_start > 0) {
        int64_t dt = time_us() - _cadl_prof_frame_start;
        if (dt < 0) dt = 0;
        _cadl_prof_frame_last_us = dt;
        _cadl_prof_frame_total_us += dt;
        if (dt > _cadl_prof_frame_max_us) _cadl_prof_frame_max_us = dt;
        _cadl_prof_frames++;
#if defined(CADL_PROFILE) && defined(CADL_GFX_H)
        const char *znames[CADL_PROF_MAX_ZONES];
        float zms[CADL_PROF_MAX_ZONES];
        for (int32_t i = 0; i < _cadl_prof_zone_count; i++) {
            znames[i] = _cadl_prof_zones[i].name;
            zms[i] = (float)_cadl_prof_zones[i].last_us / 1000.0f;
        }
        gfx_draw_profile_hud((float)dt / 1000.0f, _cadl_prof_zone_count, znames, zms);
#endif
    }
}

static inline void profile_zone_begin(const char *name) {
    int32_t idx = _cadl_prof_find_zone(name);
    if (idx >= 0) _cadl_prof_zones[idx].start_us = time_us();
}

static inline void profile_zone_end(const char *name) {
    int32_t idx = _cadl_prof_find_zone(name);
    if (idx >= 0 && _cadl_prof_zones[idx].start_us > 0) {
        int64_t dt = time_us() - _cadl_prof_zones[idx].start_us;
        if (dt < 0) dt = 0;
        _cadl_prof_zones[idx].last_us = dt;
        _cadl_prof_zones[idx].total_us += dt;
        if (dt > _cadl_prof_zones[idx].max_us) _cadl_prof_zones[idx].max_us = dt;
        _cadl_prof_zones[idx].calls++;
    }
}

static inline float profile_frame_ms(void) {
    return (float)_cadl_prof_frame_last_us / 1000.0f;
}

static inline float profile_budget_pct(void) {
    return (profile_frame_ms() / 16.6667f) * 100.0f;
}

static inline void profile_report(void) {
    if (_cadl_prof_frames == 0 && _cadl_prof_zone_count == 0) return;
    double avg_frame_ms = _cadl_prof_frames > 0 ? ((double)_cadl_prof_frame_total_us / (double)_cadl_prof_frames) / 1000.0 : 0.0;
    double max_frame_ms = (double)_cadl_prof_frame_max_us / 1000.0;
    double pct = (avg_frame_ms / 16.6667) * 100.0;
    printf("[cadl-profile] 16.6ms Frame Budget | frames=%d | avg=%.3f ms (%.1f%%) | max=%.3f ms\n",
           _cadl_prof_frames, avg_frame_ms, pct, max_frame_ms);
    for (int32_t i = 0; i < _cadl_prof_zone_count; i++) {
        CadlProfZone *z = &_cadl_prof_zones[i];
        double z_avg = z->calls > 0 ? ((double)z->total_us / (double)z->calls) / 1000.0 : 0.0;
        double z_max = (double)z->max_us / 1000.0;
        double z_pct = (z_avg / 16.6667) * 100.0;
        printf("  zone %-18s | calls=%-5d | avg=%.3f ms (%.1f%%) | max=%.3f ms\n",
               z->name, z->calls, z_avg, z_pct, z_max);
    }
    fflush(stdout);
}

#endif // CADL_V13_RUNTIME_C99_H


/* CADL v16D: Portable FIPS 180-4 SHA-256 hex digest for cadl.lock checksums */
static inline const char *sha256_hex(const char *input) {
    static const uint32_t k[64] = {
        0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
        0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
        0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
        0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
        0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
        0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
        0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
        0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u
    };
    const uint8_t *msg = (const uint8_t *)(input ? input : "");
    size_t len = strlen((const char *)msg);
    size_t total = ((len + 9 + 63) / 64) * 64;
    uint8_t *buf = (uint8_t *)calloc(total, 1);
    if (!buf) return "";
    memcpy(buf, msg, len);
    buf[len] = 0x80u;
    uint64_t bitlen = (uint64_t)len * 8u;
    for (int i = 0; i < 8; i++) buf[total - 1 - i] = (uint8_t)(bitlen >> (i * 8));
    uint32_t h[8] = {
        0x6a09e667u,0xbb67ae85u,0x3c6ef372u,0xa54ff53au,
        0x510e527fu,0x9b05688cu,0x1f83d9abu,0x5be0cd19u
    };
    for (size_t off = 0; off < total; off += 64) {
        uint32_t w[64];
        for (int i = 0; i < 16; i++) {
            const uint8_t *p = buf + off + i * 4;
            w[i] = ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
        }
        for (int i = 16; i < 64; i++) {
            uint32_t s0 = ((w[i-15] >> 7) | (w[i-15] << 25)) ^ ((w[i-15] >> 18) | (w[i-15] << 14)) ^ (w[i-15] >> 3);
            uint32_t s1 = ((w[i-2] >> 17) | (w[i-2] << 15)) ^ ((w[i-2] >> 19) | (w[i-2] << 13)) ^ (w[i-2] >> 10);
            w[i] = w[i-16] + s0 + w[i-7] + s1;
        }
        uint32_t a=h[0], b=h[1], c=h[2], d=h[3], e=h[4], f=h[5], g=h[6], hh=h[7];
        for (int i = 0; i < 64; i++) {
            uint32_t S1 = ((e >> 6) | (e << 26)) ^ ((e >> 11) | (e << 21)) ^ ((e >> 25) | (e << 7));
            uint32_t ch = (e & f) ^ ((~e) & g);
            uint32_t t1 = hh + S1 + ch + k[i] + w[i];
            uint32_t S0 = ((a >> 2) | (a << 30)) ^ ((a >> 13) | (a << 19)) ^ ((a >> 22) | (a << 10));
            uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            uint32_t t2 = S0 + maj;
            hh = g; g = f; f = e; e = d + t1;
            d = c; c = b; b = a; a = t1 + t2;
        }
        h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d; h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=hh;
    }
    free(buf);
    char *out = (char *)malloc(65);
    if (!out) return "";
    static const char hx[] = "0123456789abcdef";
    for (int i = 0; i < 8; i++) {
        for (int j = 7; j >= 0; j--) {
            out[i * 8 + (7 - j)] = hx[(h[i] >> (j * 4)) & 0xFu];
        }
    }
    out[64] = '\0';
    return out;
}


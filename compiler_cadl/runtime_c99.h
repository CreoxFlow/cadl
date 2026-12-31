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

#endif // CADL_V13_RUNTIME_C99_H

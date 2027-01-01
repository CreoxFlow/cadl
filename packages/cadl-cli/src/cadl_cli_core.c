/* cadl_cli_core.c — Portable ISO C99 Native CLI Framework for CADL */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_CLI_MAX_FLAGS  32
#define CADL_CLI_MAX_POS    32
#define CADL_CLI_MAX_TOKS   64
#define CADL_CLI_MAX_STR    128
#define CADL_CLI_TBL_ROWS   32
#define CADL_CLI_TBL_COLS   8
#define CADL_CLI_TBL_CELL   64

typedef struct {
    char name[64];
    char value[CADL_CLI_MAX_STR];
} CadlCliFlag;

static char g_cli_subcmd[64] = "";
static CadlCliFlag g_cli_flags[CADL_CLI_MAX_FLAGS];
static int g_cli_flag_count = 0;
static char g_cli_pos[CADL_CLI_MAX_POS][CADL_CLI_MAX_STR];
static int g_cli_pos_count = 0;

static char g_cli_tbl[CADL_CLI_TBL_ROWS][CADL_CLI_TBL_COLS][CADL_CLI_TBL_CELL];
static int g_cli_tbl_rows = 0;
static int g_cli_tbl_cols = 0;
static char g_cli_tbl_out[4096];

static char g_cli_ret[16][512];
static int g_cli_ret_idx = 0;

static const char *cadl_cli_dup_ret(const char *s) {
    char *buf = g_cli_ret[g_cli_ret_idx & 15];
    g_cli_ret_idx++;
    if (!s) { buf[0] = '\0'; return buf; }
    strncpy(buf, s, 511);
    buf[511] = '\0';
    return buf;
}

static void cadl_cli_copy(char *dst, size_t cap, const char *src) {
    if (cap == 0) return;
    if (!src) { dst[0] = '\0'; return; }
    strncpy(dst, src, cap - 1);
    dst[cap - 1] = '\0';
}

void cadl_cli_reset(void) {
    g_cli_subcmd[0] = '\0';
    g_cli_flag_count = 0;
    g_cli_pos_count = 0;
}

static int cadl_cli_split(const char *cmdline, char toks[CADL_CLI_MAX_TOKS][CADL_CLI_MAX_STR]) {
    int n = 0;
    const char *p = cmdline;
    if (!cmdline) return 0;
    while (*p && n < CADL_CLI_MAX_TOKS) {
        int len = 0;
        while (*p && isspace((unsigned char)*p)) p++;
        if (!*p) break;
        if (*p == '"' || *p == '\'') {
            char q = *p++;
            while (*p && *p != q) {
                if (len < CADL_CLI_MAX_STR - 1) toks[n][len++] = *p;
                p++;
            }
            if (*p == q) p++;
        } else {
            while (*p && !isspace((unsigned char)*p)) {
                if (len < CADL_CLI_MAX_STR - 1) toks[n][len++] = *p;
                p++;
            }
        }
        toks[n][len] = '\0';
        n++;
    }
    return n;
}

static void cadl_cli_add_flag(const char *name, const char *val) {
    int i;
    for (i = 0; i < g_cli_flag_count; i++) {
        if (strcmp(g_cli_flags[i].name, name) == 0) {
            cadl_cli_copy(g_cli_flags[i].value, sizeof(g_cli_flags[i].value), val);
            return;
        }
    }
    if (g_cli_flag_count < CADL_CLI_MAX_FLAGS) {
        cadl_cli_copy(g_cli_flags[g_cli_flag_count].name, sizeof(g_cli_flags[g_cli_flag_count].name), name);
        cadl_cli_copy(g_cli_flags[g_cli_flag_count].value, sizeof(g_cli_flags[g_cli_flag_count].value), val);
        g_cli_flag_count++;
    }
}

int cadl_cli_parse(const char *cmdline) {
    char toks[CADL_CLI_MAX_TOKS][CADL_CLI_MAX_STR];
    int n, i;
    cadl_cli_reset();
    n = cadl_cli_split(cmdline, toks);
    for (i = 0; i < n; i++) {
        const char *tok = toks[i];
        if (strncmp(tok, "--", 2) == 0 && tok[2] != '\0') {
            const char *eq = strchr(tok + 2, '=');
            if (eq) {
                char k[64];
                size_t klen = (size_t)(eq - (tok + 2));
                if (klen >= sizeof(k)) klen = sizeof(k) - 1;
                memcpy(k, tok + 2, klen);
                k[klen] = '\0';
                cadl_cli_add_flag(k, eq + 1);
            } else {
                cadl_cli_add_flag(tok + 2, "1");
            }
        } else if (tok[0] == '-' && tok[1] != '\0' && tok[1] != '-') {
            const char *k = tok + 1;
            if (i + 1 < n && toks[i + 1][0] != '-') {
                cadl_cli_add_flag(k, toks[i + 1]);
                i++;
            } else {
                cadl_cli_add_flag(k, "1");
            }
        } else {
            if (g_cli_subcmd[0] == '\0') {
                cadl_cli_copy(g_cli_subcmd, sizeof(g_cli_subcmd), tok);
            } else if (g_cli_pos_count < CADL_CLI_MAX_POS) {
                cadl_cli_copy(g_cli_pos[g_cli_pos_count++], CADL_CLI_MAX_STR, tok);
            }
        }
    }
    return n;
}

const char *cadl_cli_subcommand(void) {
    return cadl_cli_dup_ret(g_cli_subcmd);
}

int cadl_cli_has_flag(const char *name) {
    int i;
    if (!name) return 0;
    for (i = 0; i < g_cli_flag_count; i++) {
        if (strcmp(g_cli_flags[i].name, name) == 0) return 1;
    }
    return 0;
}

const char *cadl_cli_flag(const char *name, const char *fallback) {
    int i;
    if (name) {
        for (i = 0; i < g_cli_flag_count; i++) {
            if (strcmp(g_cli_flags[i].name, name) == 0) {
                return cadl_cli_dup_ret(g_cli_flags[i].value);
            }
        }
    }
    return cadl_cli_dup_ret(fallback ? fallback : "");
}

int cadl_cli_flag_i32(const char *name, int fallback) {
    int i;
    if (name) {
        for (i = 0; i < g_cli_flag_count; i++) {
            if (strcmp(g_cli_flags[i].name, name) == 0) {
                return atoi(g_cli_flags[i].value);
            }
        }
    }
    return fallback;
}

int cadl_cli_pos_count(void) {
    return g_cli_pos_count;
}

const char *cadl_cli_pos(int idx) {
    if (idx < 0 || idx >= g_cli_pos_count) return cadl_cli_dup_ret("");
    return cadl_cli_dup_ret(g_cli_pos[idx]);
}

const char *cadl_cli_style(const char *text, int color_code, int bold) {
    char tmp[512];
    if (!text) text = "";
    if (bold) {
        snprintf(tmp, sizeof(tmp), "\x1b[1;%dm%s\x1b[0m", color_code, text);
    } else {
        snprintf(tmp, sizeof(tmp), "\x1b[%dm%s\x1b[0m", color_code, text);
    }
    return cadl_cli_dup_ret(tmp);
}

void cadl_cli_table_reset(void) {
    memset(g_cli_tbl, 0, sizeof(g_cli_tbl));
    g_cli_tbl_rows = 0;
    g_cli_tbl_cols = 0;
}

int cadl_cli_table_add_row(const char *pipe_row) {
    int c = 0;
    const char *p = pipe_row;
    if (!pipe_row || g_cli_tbl_rows >= CADL_CLI_TBL_ROWS) return 0;
    while (c < CADL_CLI_TBL_COLS) {
        const char *bar = strchr(p, '|');
        size_t len = bar ? (size_t)(bar - p) : strlen(p);
        if (len >= CADL_CLI_TBL_CELL) len = CADL_CLI_TBL_CELL - 1;
        memcpy(g_cli_tbl[g_cli_tbl_rows][c], p, len);
        g_cli_tbl[g_cli_tbl_rows][c][len] = '\0';
        c++;
        if (!bar) break;
        p = bar + 1;
    }
    if (c > g_cli_tbl_cols) g_cli_tbl_cols = c;
    g_cli_tbl_rows++;
    return g_cli_tbl_rows;
}

static void cadl_cli_append(char *out, size_t cap, size_t *pos, const char *s) {
    while (*s && *pos + 1 < cap) {
        out[(*pos)++] = *s++;
    }
    out[*pos] = '\0';
}

static void cadl_cli_append_ch(char *out, size_t cap, size_t *pos, char ch, int count) {
    int i;
    for (i = 0; i < count && *pos + 1 < cap; i++) {
        out[(*pos)++] = ch;
    }
    out[*pos] = '\0';
}

const char *cadl_cli_table_render(void) {
    int widths[CADL_CLI_TBL_COLS];
    int r, c;
    size_t pos = 0;
    size_t cap = sizeof(g_cli_tbl_out);
    g_cli_tbl_out[0] = '\0';
    if (g_cli_tbl_rows <= 0 || g_cli_tbl_cols <= 0) return g_cli_tbl_out;

    for (c = 0; c < g_cli_tbl_cols; c++) {
        widths[c] = 1;
        for (r = 0; r < g_cli_tbl_rows; r++) {
            int l = (int)strlen(g_cli_tbl[r][c]);
            if (l > widths[c]) widths[c] = l;
        }
    }

    /* Top border */
    cadl_cli_append(g_cli_tbl_out, cap, &pos, "+");
    for (c = 0; c < g_cli_tbl_cols; c++) {
        cadl_cli_append_ch(g_cli_tbl_out, cap, &pos, '-', widths[c] + 2);
        cadl_cli_append(g_cli_tbl_out, cap, &pos, "+");
    }
    cadl_cli_append(g_cli_tbl_out, cap, &pos, "\n");

    for (r = 0; r < g_cli_tbl_rows; r++) {
        cadl_cli_append(g_cli_tbl_out, cap, &pos, "|");
        for (c = 0; c < g_cli_tbl_cols; c++) {
            int l = (int)strlen(g_cli_tbl[r][c]);
            cadl_cli_append(g_cli_tbl_out, cap, &pos, " ");
            cadl_cli_append(g_cli_tbl_out, cap, &pos, g_cli_tbl[r][c]);
            cadl_cli_append_ch(g_cli_tbl_out, cap, &pos, ' ', widths[c] - l + 1);
            cadl_cli_append(g_cli_tbl_out, cap, &pos, "|");
        }
        cadl_cli_append(g_cli_tbl_out, cap, &pos, "\n");
        if (r == 0) {
            cadl_cli_append(g_cli_tbl_out, cap, &pos, "+");
            for (c = 0; c < g_cli_tbl_cols; c++) {
                cadl_cli_append_ch(g_cli_tbl_out, cap, &pos, '=', widths[c] + 2);
                cadl_cli_append(g_cli_tbl_out, cap, &pos, "+");
            }
            cadl_cli_append(g_cli_tbl_out, cap, &pos, "\n");
        }
    }

    /* Bottom border */
    cadl_cli_append(g_cli_tbl_out, cap, &pos, "+");
    for (c = 0; c < g_cli_tbl_cols; c++) {
        cadl_cli_append_ch(g_cli_tbl_out, cap, &pos, '-', widths[c] + 2);
        cadl_cli_append(g_cli_tbl_out, cap, &pos, "+");
    }
    return g_cli_tbl_out;
}

const char *cadl_cli_progress(const char *label, int current, int total, int width) {
    char bar[128];
    char tmp[512];
    int filled, pct, i;
    if (width < 4) width = 4;
    if (width > 100) width = 100;
    if (total <= 0) total = 1;
    if (current < 0) current = 0;
    if (current > total) current = total;
    filled = (current * width) / total;
    pct = (current * 100) / total;
    for (i = 0; i < width; i++) bar[i] = (i < filled) ? '#' : '-';
    bar[width] = '\0';
    snprintf(tmp, sizeof(tmp), "%s [%s] %d%% (%d/%d)", label ? label : "", bar, pct, current, total);
    return cadl_cli_dup_ret(tmp);
}

/* cadl_sqlite_core.c — Portable ISO C99 Embedded Relational SQL Engine for CADL */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CADL_SQL_MAX_TABLES 8
#define CADL_SQL_MAX_COLS   12
#define CADL_SQL_MAX_ROWS   128
#define CADL_SQL_MAX_CELL   64
#define CADL_SQL_MAX_NAME   32
#define CADL_SQL_MAX_TOKENS 128

typedef struct {
    int used;
    char name[CADL_SQL_MAX_NAME];
    int col_count;
    char cols[CADL_SQL_MAX_COLS][CADL_SQL_MAX_NAME];
    int row_count;
    char rows[CADL_SQL_MAX_ROWS][CADL_SQL_MAX_COLS][CADL_SQL_MAX_CELL];
} CadlSqlTable;

typedef struct {
    CadlSqlTable tables[CADL_SQL_MAX_TABLES];
    int table_count;
} CadlSqlDb;

typedef struct {
    int col_count;
    char col_names[CADL_SQL_MAX_COLS][CADL_SQL_MAX_NAME];
    int row_count;
    char rows[CADL_SQL_MAX_ROWS][CADL_SQL_MAX_COLS][CADL_SQL_MAX_CELL];
} CadlSqlResult;

static CadlSqlDb g_sql_db;
static CadlSqlDb g_sql_tx_backup;
static int g_sql_in_tx = 0;
static CadlSqlResult g_sql_res;
static int g_sql_changes = 0;
static char g_sql_err[256] = "";
static char g_sql_path[256] = "";

static char g_sql_ret[16][256];
static int g_sql_ret_idx = 0;

static const char *cadl_sql_dup_ret(const char *s) {
    char *buf = g_sql_ret[g_sql_ret_idx & 15];
    g_sql_ret_idx++;
    if (!s) { buf[0] = '\0'; return buf; }
    strncpy(buf, s, 255);
    buf[255] = '\0';
    return buf;
}

static void cadl_sql_set_err(const char *msg) {
    strncpy(g_sql_err, msg ? msg : "", sizeof(g_sql_err) - 1);
    g_sql_err[sizeof(g_sql_err) - 1] = '\0';
}

static int cadl_sql_ieq(const char *a, const char *b) {
    while (*a && *b) {
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) return 0;
        a++; b++;
    }
    return (*a == '\0' && *b == '\0');
}

static void cadl_sql_copy_str(char *dst, size_t cap, const char *src) {
    if (cap == 0) return;
    if (!src) { dst[0] = '\0'; return; }
    strncpy(dst, src, cap - 1);
    dst[cap - 1] = '\0';
}

typedef struct {
    char text[CADL_SQL_MAX_CELL];
    int is_string;
} CadlSqlTok;

static int cadl_sql_tokenize(const char *sql, CadlSqlTok *toks, int max_toks) {
    int n = 0;
    const char *p = sql;
    while (*p && n < max_toks) {
        while (*p && (isspace((unsigned char)*p) || *p == ';')) p++;
        if (!*p) break;
        if (*p == '\'') {
            p++;
            int len = 0;
            while (*p && *p != '\'') {
                if (len < CADL_SQL_MAX_CELL - 1) toks[n].text[len++] = *p;
                p++;
            }
            if (*p == '\'') p++;
            toks[n].text[len] = '\0';
            toks[n].is_string = 1;
            n++;
        } else if ((*p == '!' || *p == '<' || *p == '>') && p[1] == '=') {
            toks[n].text[0] = p[0];
            toks[n].text[1] = p[1];
            toks[n].text[2] = '\0';
            toks[n].is_string = 0;
            n++;
            p += 2;
        } else if (*p == '(' || *p == ')' || *p == ',' || *p == '=' || *p == '<' || *p == '>' || *p == '*') {
            toks[n].text[0] = *p;
            toks[n].text[1] = '\0';
            toks[n].is_string = 0;
            n++;
            p++;
        } else {
            int len = 0;
            while (*p && !isspace((unsigned char)*p) && *p != '(' && *p != ')' &&
                   *p != ',' && *p != ';' && *p != '=' && *p != '<' && *p != '>' && *p != '!') {
                if (len < CADL_SQL_MAX_CELL - 1) toks[n].text[len++] = *p;
                p++;
            }
            toks[n].text[len] = '\0';
            toks[n].is_string = 0;
            n++;
        }
    }
    return n;
}

static CadlSqlTable *cadl_sql_find_table(const char *name) {
    int i;
    for (i = 0; i < g_sql_db.table_count; i++) {
        if (g_sql_db.tables[i].used && cadl_sql_ieq(g_sql_db.tables[i].name, name)) {
            return &g_sql_db.tables[i];
        }
    }
    return NULL;
}

static int cadl_sql_find_col(const CadlSqlTable *t, const char *col_name) {
    int i;
    for (i = 0; i < t->col_count; i++) {
        if (cadl_sql_ieq(t->cols[i], col_name)) return i;
    }
    return -1;
}

static int cadl_sql_is_num(const char *s, double *out) {
    char *end = NULL;
    if (!s || !*s) return 0;
    *out = strtod(s, &end);
    return (end != s && *end == '\0');
}

static int cadl_sql_cmp_vals(const char *a, const char *b) {
    double da = 0.0, db = 0.0;
    if (cadl_sql_is_num(a, &da) && cadl_sql_is_num(b, &db)) {
        if (da < db) return -1;
        if (da > db) return 1;
        return 0;
    }
    return strcmp(a, b);
}

static int cadl_sql_eval_where(const CadlSqlTable *t, int row, int col_idx, const char *op, const char *val) {
    int c;
    if (col_idx < 0) return 1;
    c = cadl_sql_cmp_vals(t->rows[row][col_idx], val);
    if (strcmp(op, "=") == 0)  return c == 0;
    if (strcmp(op, "!=") == 0) return c != 0;
    if (strcmp(op, "<") == 0)  return c < 0;
    if (strcmp(op, ">") == 0)  return c > 0;
    if (strcmp(op, "<=") == 0) return c <= 0;
    if (strcmp(op, ">=") == 0) return c >= 0;
    return 0;
}

int cadl_sql_load(const char *path) {
    FILE *f;
    char line[1024];
    int tcount = 0, ti;
    if (!path || !*path) return 0;
    f = fopen(path, "r");
    if (!f) { cadl_sql_set_err("cannot open db file"); return 0; }
    if (!fgets(line, sizeof(line), f) || strncmp(line, "CADLDB1", 7) != 0) {
        fclose(f);
        cadl_sql_set_err("invalid db header");
        return 0;
    }
    memset(&g_sql_db, 0, sizeof(g_sql_db));
    g_sql_in_tx = 0;
    if (!fgets(line, sizeof(line), f)) { fclose(f); return 1; }
    tcount = atoi(line);
    if (tcount > CADL_SQL_MAX_TABLES) tcount = CADL_SQL_MAX_TABLES;
    for (ti = 0; ti < tcount; ti++) {
        CadlSqlTable *t = &g_sql_db.tables[ti];
        int ci, ri, rcount;
        if (!fgets(line, sizeof(line), f)) break;
        line[strcspn(line, "\r\n")] = '\0';
        t->used = 1;
        cadl_sql_copy_str(t->name, sizeof(t->name), line);
        if (!fgets(line, sizeof(line), f)) break;
        t->col_count = atoi(line);
        if (t->col_count > CADL_SQL_MAX_COLS) t->col_count = CADL_SQL_MAX_COLS;
        for (ci = 0; ci < t->col_count; ci++) {
            if (!fgets(line, sizeof(line), f)) break;
            line[strcspn(line, "\r\n")] = '\0';
            cadl_sql_copy_str(t->cols[ci], sizeof(t->cols[ci]), line);
        }
        if (!fgets(line, sizeof(line), f)) break;
        rcount = atoi(line);
        if (rcount > CADL_SQL_MAX_ROWS) rcount = CADL_SQL_MAX_ROWS;
        t->row_count = rcount;
        for (ri = 0; ri < rcount; ri++) {
            for (ci = 0; ci < t->col_count; ci++) {
                if (!fgets(line, sizeof(line), f)) break;
                line[strcspn(line, "\r\n")] = '\0';
                cadl_sql_copy_str(t->rows[ri][ci], sizeof(t->rows[ri][ci]), line);
            }
        }
        g_sql_db.table_count++;
    }
    fclose(f);
    cadl_sql_set_err("");
    return 1;
}

int cadl_sql_save(const char *path) {
    FILE *f;
    const char *target = (path && *path) ? path : g_sql_path;
    int ti, ci, ri;
    if (!target || !*target || strcmp(target, ":memory:") == 0) {
        cadl_sql_set_err("no output path");
        return 0;
    }
    f = fopen(target, "w");
    if (!f) { cadl_sql_set_err("cannot write db file"); return 0; }
    fprintf(f, "CADLDB1\n%d\n", g_sql_db.table_count);
    for (ti = 0; ti < g_sql_db.table_count; ti++) {
        const CadlSqlTable *t = &g_sql_db.tables[ti];
        fprintf(f, "%s\n%d\n", t->name, t->col_count);
        for (ci = 0; ci < t->col_count; ci++) {
            fprintf(f, "%s\n", t->cols[ci]);
        }
        fprintf(f, "%d\n", t->row_count);
        for (ri = 0; ri < t->row_count; ri++) {
            for (ci = 0; ci < t->col_count; ci++) {
                fprintf(f, "%s\n", t->rows[ri][ci]);
            }
        }
    }
    fclose(f);
    cadl_sql_set_err("");
    return 1;
}

int cadl_sql_open(const char *path) {
    memset(&g_sql_db, 0, sizeof(g_sql_db));
    memset(&g_sql_res, 0, sizeof(g_sql_res));
    g_sql_in_tx = 0;
    g_sql_changes = 0;
    cadl_sql_set_err("");
    cadl_sql_copy_str(g_sql_path, sizeof(g_sql_path), path ? path : ":memory:");
    if (path && *path && strcmp(path, ":memory:") != 0) {
        FILE *probe = fopen(path, "r");
        if (probe) {
            fclose(probe);
            return cadl_sql_load(path);
        }
    }
    return 1;
}

void cadl_sql_close(void) {
    memset(&g_sql_db, 0, sizeof(g_sql_db));
    memset(&g_sql_res, 0, sizeof(g_sql_res));
    g_sql_in_tx = 0;
    g_sql_changes = 0;
    g_sql_path[0] = '\0';
}

static int cadl_sql_exec_create(const CadlSqlTok *toks, int n) {
    int i = 2;
    CadlSqlTable *t;
    if (n < 5 || !cadl_sql_ieq(toks[1].text, "TABLE")) {
        cadl_sql_set_err("syntax error in CREATE TABLE");
        return 0;
    }
    if (cadl_sql_find_table(toks[i].text)) {
        cadl_sql_set_err("table already exists");
        return 0;
    }
    if (g_sql_db.table_count >= CADL_SQL_MAX_TABLES) {
        cadl_sql_set_err("max tables reached");
        return 0;
    }
    t = &g_sql_db.tables[g_sql_db.table_count++];
    memset(t, 0, sizeof(*t));
    t->used = 1;
    cadl_sql_copy_str(t->name, sizeof(t->name), toks[i].text);
    i++;
    if (i >= n || strcmp(toks[i].text, "(") != 0) {
        cadl_sql_set_err("expected '(' in CREATE TABLE");
        return 0;
    }
    i++;
    while (i < n && strcmp(toks[i].text, ")") != 0) {
        if (t->col_count < CADL_SQL_MAX_COLS) {
            cadl_sql_copy_str(t->cols[t->col_count++], CADL_SQL_MAX_NAME, toks[i].text);
        }
        i++;
        while (i < n && strcmp(toks[i].text, ",") != 0 && strcmp(toks[i].text, ")") != 0) {
            i++;
        }
        if (i < n && strcmp(toks[i].text, ",") == 0) i++;
    }
    return 1;
}

static int cadl_sql_exec_insert(const CadlSqlTok *toks, int n) {
    CadlSqlTable *t;
    int col_map[CADL_SQL_MAX_COLS];
    int map_count = 0;
    int i = 2, r, vi = 0;
    if (n < 6 || !cadl_sql_ieq(toks[1].text, "INTO")) {
        cadl_sql_set_err("syntax error in INSERT");
        return 0;
    }
    t = cadl_sql_find_table(toks[i].text);
    if (!t) { cadl_sql_set_err("table not found"); return 0; }
    if (t->row_count >= CADL_SQL_MAX_ROWS) { cadl_sql_set_err("table full"); return 0; }
    i++;
    if (i < n && strcmp(toks[i].text, "(") == 0) {
        i++;
        while (i < n && strcmp(toks[i].text, ")") != 0) {
            int ci = cadl_sql_find_col(t, toks[i].text);
            if (ci < 0) { cadl_sql_set_err("unknown column in INSERT"); return 0; }
            if (map_count < CADL_SQL_MAX_COLS) col_map[map_count++] = ci;
            i++;
            if (i < n && strcmp(toks[i].text, ",") == 0) i++;
        }
        if (i < n && strcmp(toks[i].text, ")") == 0) i++;
    } else {
        for (map_count = 0; map_count < t->col_count; map_count++) col_map[map_count] = map_count;
    }
    if (i >= n || !cadl_sql_ieq(toks[i].text, "VALUES")) {
        cadl_sql_set_err("expected VALUES");
        return 0;
    }
    i++;
    if (i >= n || strcmp(toks[i].text, "(") != 0) {
        cadl_sql_set_err("expected '(' after VALUES");
        return 0;
    }
    i++;
    r = t->row_count;
    memset(t->rows[r], 0, sizeof(t->rows[r]));
    while (i < n && strcmp(toks[i].text, ")") != 0) {
        if (vi < map_count) {
            cadl_sql_copy_str(t->rows[r][col_map[vi]], CADL_SQL_MAX_CELL, toks[i].text);
        }
        vi++;
        i++;
        if (i < n && strcmp(toks[i].text, ",") == 0) i++;
    }
    t->row_count++;
    g_sql_changes = 1;
    return 1;
}

static int cadl_sql_exec_select(const CadlSqlTok *toks, int n) {
    int i = 1;
    int is_count = 0;
    int sel_all = 0;
    char sel_names[CADL_SQL_MAX_COLS][CADL_SQL_MAX_NAME];
    int sel_count = 0;
    int sel_idx[CADL_SQL_MAX_COLS];
    CadlSqlTable *t;
    int where_col = -1;
    char where_op[4] = "";
    char where_val[CADL_SQL_MAX_CELL] = "";
    int order_col = -1;
    int order_desc = 0;
    int limit = -1;
    int matched[CADL_SQL_MAX_ROWS];
    int mcount = 0;
    int r, c, a, b;

    memset(&g_sql_res, 0, sizeof(g_sql_res));
    if (i + 3 < n && cadl_sql_ieq(toks[i].text, "COUNT") && strcmp(toks[i + 1].text, "(") == 0) {
        is_count = 1;
        i += 4;
    } else if (i < n && strcmp(toks[i].text, "*") == 0) {
        sel_all = 1;
        i++;
    } else {
        while (i < n && !cadl_sql_ieq(toks[i].text, "FROM")) {
            if (strcmp(toks[i].text, ",") != 0 && sel_count < CADL_SQL_MAX_COLS) {
                cadl_sql_copy_str(sel_names[sel_count++], CADL_SQL_MAX_NAME, toks[i].text);
            }
            i++;
        }
    }
    if (i >= n || !cadl_sql_ieq(toks[i].text, "FROM") || i + 1 >= n) {
        cadl_sql_set_err("expected FROM in SELECT");
        return 0;
    }
    i++;
    t = cadl_sql_find_table(toks[i].text);
    if (!t) { cadl_sql_set_err("table not found"); return 0; }
    i++;

    while (i < n) {
        if (cadl_sql_ieq(toks[i].text, "WHERE") && i + 3 < n) {
            where_col = cadl_sql_find_col(t, toks[i + 1].text);
            if (where_col < 0) { cadl_sql_set_err("unknown WHERE column"); return 0; }
            cadl_sql_copy_str(where_op, sizeof(where_op), toks[i + 2].text);
            cadl_sql_copy_str(where_val, sizeof(where_val), toks[i + 3].text);
            i += 4;
        } else if (cadl_sql_ieq(toks[i].text, "ORDER") && i + 2 < n && cadl_sql_ieq(toks[i + 1].text, "BY")) {
            order_col = cadl_sql_find_col(t, toks[i + 2].text);
            if (order_col < 0) { cadl_sql_set_err("unknown ORDER BY column"); return 0; }
            i += 3;
            if (i < n && cadl_sql_ieq(toks[i].text, "DESC")) { order_desc = 1; i++; }
            else if (i < n && cadl_sql_ieq(toks[i].text, "ASC")) { order_desc = 0; i++; }
        } else if (cadl_sql_ieq(toks[i].text, "LIMIT") && i + 1 < n) {
            limit = atoi(toks[i + 1].text);
            i += 2;
        } else {
            i++;
        }
    }

    for (r = 0; r < t->row_count; r++) {
        if (cadl_sql_eval_where(t, r, where_col, where_op, where_val)) {
            matched[mcount++] = r;
        }
    }

    if (is_count) {
        g_sql_res.col_count = 1;
        cadl_sql_copy_str(g_sql_res.col_names[0], CADL_SQL_MAX_NAME, "COUNT(*)");
        g_sql_res.row_count = 1;
        snprintf(g_sql_res.rows[0][0], CADL_SQL_MAX_CELL, "%d", mcount);
        return 1;
    }

    if (order_col >= 0 && mcount > 1) {
        for (a = 0; a < mcount - 1; a++) {
            for (b = a + 1; b < mcount; b++) {
                int cmp = cadl_sql_cmp_vals(t->rows[matched[a]][order_col], t->rows[matched[b]][order_col]);
                if ((!order_desc && cmp > 0) || (order_desc && cmp < 0)) {
                    int tmp = matched[a];
                    matched[a] = matched[b];
                    matched[b] = tmp;
                }
            }
        }
    }

    if (limit >= 0 && limit < mcount) mcount = limit;

    if (sel_all) {
        sel_count = t->col_count;
        for (c = 0; c < sel_count; c++) {
            sel_idx[c] = c;
            cadl_sql_copy_str(g_sql_res.col_names[c], CADL_SQL_MAX_NAME, t->cols[c]);
        }
    } else {
        for (c = 0; c < sel_count; c++) {
            sel_idx[c] = cadl_sql_find_col(t, sel_names[c]);
            if (sel_idx[c] < 0) { cadl_sql_set_err("unknown SELECT column"); return 0; }
            cadl_sql_copy_str(g_sql_res.col_names[c], CADL_SQL_MAX_NAME, t->cols[sel_idx[c]]);
        }
    }

    g_sql_res.col_count = sel_count;
    g_sql_res.row_count = mcount;
    for (r = 0; r < mcount; r++) {
        for (c = 0; c < sel_count; c++) {
            cadl_sql_copy_str(g_sql_res.rows[r][c], CADL_SQL_MAX_CELL, t->rows[matched[r]][sel_idx[c]]);
        }
    }
    return 1;
}

static int cadl_sql_exec_update(const CadlSqlTok *toks, int n) {
    CadlSqlTable *t;
    int set_cols[CADL_SQL_MAX_COLS];
    char set_vals[CADL_SQL_MAX_COLS][CADL_SQL_MAX_CELL];
    int set_count = 0;
    int where_col = -1;
    char where_op[4] = "";
    char where_val[CADL_SQL_MAX_CELL] = "";
    int i = 1, r, s;

    if (n < 6) { cadl_sql_set_err("syntax error in UPDATE"); return 0; }
    t = cadl_sql_find_table(toks[i].text);
    if (!t) { cadl_sql_set_err("table not found"); return 0; }
    i++;
    if (i >= n || !cadl_sql_ieq(toks[i].text, "SET")) {
        cadl_sql_set_err("expected SET");
        return 0;
    }
    i++;
    while (i + 2 < n && !cadl_sql_ieq(toks[i].text, "WHERE")) {
        int ci = cadl_sql_find_col(t, toks[i].text);
        if (ci < 0 || strcmp(toks[i + 1].text, "=") != 0) {
            cadl_sql_set_err("invalid SET clause");
            return 0;
        }
        if (set_count < CADL_SQL_MAX_COLS) {
            set_cols[set_count] = ci;
            cadl_sql_copy_str(set_vals[set_count], CADL_SQL_MAX_CELL, toks[i + 2].text);
            set_count++;
        }
        i += 3;
        if (i < n && strcmp(toks[i].text, ",") == 0) i++;
    }
    if (i + 3 < n && cadl_sql_ieq(toks[i].text, "WHERE")) {
        where_col = cadl_sql_find_col(t, toks[i + 1].text);
        if (where_col < 0) { cadl_sql_set_err("unknown WHERE column"); return 0; }
        cadl_sql_copy_str(where_op, sizeof(where_op), toks[i + 2].text);
        cadl_sql_copy_str(where_val, sizeof(where_val), toks[i + 3].text);
    }
    g_sql_changes = 0;
    for (r = 0; r < t->row_count; r++) {
        if (cadl_sql_eval_where(t, r, where_col, where_op, where_val)) {
            for (s = 0; s < set_count; s++) {
                cadl_sql_copy_str(t->rows[r][set_cols[s]], CADL_SQL_MAX_CELL, set_vals[s]);
            }
            g_sql_changes++;
        }
    }
    return 1;
}

static int cadl_sql_exec_delete(const CadlSqlTok *toks, int n) {
    CadlSqlTable *t;
    int where_col = -1;
    char where_op[4] = "";
    char where_val[CADL_SQL_MAX_CELL] = "";
    int i = 2, r, dst = 0;

    if (n < 3 || !cadl_sql_ieq(toks[1].text, "FROM")) {
        cadl_sql_set_err("syntax error in DELETE");
        return 0;
    }
    t = cadl_sql_find_table(toks[i].text);
    if (!t) { cadl_sql_set_err("table not found"); return 0; }
    i++;
    if (i + 3 < n && cadl_sql_ieq(toks[i].text, "WHERE")) {
        where_col = cadl_sql_find_col(t, toks[i + 1].text);
        if (where_col < 0) { cadl_sql_set_err("unknown WHERE column"); return 0; }
        cadl_sql_copy_str(where_op, sizeof(where_op), toks[i + 2].text);
        cadl_sql_copy_str(where_val, sizeof(where_val), toks[i + 3].text);
    }
    g_sql_changes = 0;
    for (r = 0; r < t->row_count; r++) {
        if (cadl_sql_eval_where(t, r, where_col, where_op, where_val)) {
            g_sql_changes++;
        } else {
            if (dst != r) {
                memcpy(t->rows[dst], t->rows[r], sizeof(t->rows[r]));
            }
            dst++;
        }
    }
    t->row_count = dst;
    return 1;
}

int cadl_sql_exec(const char *sql) {
    CadlSqlTok toks[CADL_SQL_MAX_TOKENS];
    int n;
    cadl_sql_set_err("");
    if (!sql || !*sql) return 0;
    n = cadl_sql_tokenize(sql, toks, CADL_SQL_MAX_TOKENS);
    if (n <= 0) return 0;

    if (cadl_sql_ieq(toks[0].text, "BEGIN")) {
        g_sql_tx_backup = g_sql_db;
        g_sql_in_tx = 1;
        return 1;
    }
    if (cadl_sql_ieq(toks[0].text, "COMMIT")) {
        g_sql_in_tx = 0;
        return 1;
    }
    if (cadl_sql_ieq(toks[0].text, "ROLLBACK")) {
        if (!g_sql_in_tx) { cadl_sql_set_err("no active transaction"); return 0; }
        g_sql_db = g_sql_tx_backup;
        g_sql_in_tx = 0;
        return 1;
    }
    if (cadl_sql_ieq(toks[0].text, "CREATE")) return cadl_sql_exec_create(toks, n);
    if (cadl_sql_ieq(toks[0].text, "INSERT")) return cadl_sql_exec_insert(toks, n);
    if (cadl_sql_ieq(toks[0].text, "SELECT")) return cadl_sql_exec_select(toks, n);
    if (cadl_sql_ieq(toks[0].text, "UPDATE")) return cadl_sql_exec_update(toks, n);
    if (cadl_sql_ieq(toks[0].text, "DELETE")) return cadl_sql_exec_delete(toks, n);

    cadl_sql_set_err("unsupported SQL statement");
    return 0;
}

int cadl_sql_changes(void) { return g_sql_changes; }
int cadl_sql_row_count(void) { return g_sql_res.row_count; }
int cadl_sql_col_count(void) { return g_sql_res.col_count; }

const char *cadl_sql_col_name(int col) {
    if (col < 0 || col >= g_sql_res.col_count) return cadl_sql_dup_ret("");
    return cadl_sql_dup_ret(g_sql_res.col_names[col]);
}

const char *cadl_sql_cell(int row, int col) {
    if (row < 0 || row >= g_sql_res.row_count || col < 0 || col >= g_sql_res.col_count) {
        return cadl_sql_dup_ret("");
    }
    return cadl_sql_dup_ret(g_sql_res.rows[row][col]);
}

int cadl_sql_cell_i32(int row, int col) {
    if (row < 0 || row >= g_sql_res.row_count || col < 0 || col >= g_sql_res.col_count) {
        return 0;
    }
    return atoi(g_sql_res.rows[row][col]);
}

const char *cadl_sql_last_error(void) {
    return cadl_sql_dup_ret(g_sql_err);
}

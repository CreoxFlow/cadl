#ifndef CADL_SQLITE_H
#define CADL_SQLITE_H

#ifdef __cplusplus
extern "C" {
#endif

int cadl_sql_open(const char *path);
void cadl_sql_close(void);
int cadl_sql_exec(const char *sql);
int cadl_sql_save(const char *path);
int cadl_sql_load(const char *path);
int cadl_sql_changes(void);
int cadl_sql_row_count(void);
int cadl_sql_col_count(void);
const char *cadl_sql_col_name(int col);
const char *cadl_sql_cell(int row, int col);
int cadl_sql_cell_i32(int row, int col);
const char *cadl_sql_last_error(void);

#ifdef __cplusplus
}
#endif

#ifndef CADL_SQLITE_NO_IMPL
#include "../src/cadl_sqlite_core.c"
#endif

#endif

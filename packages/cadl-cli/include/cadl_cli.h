#ifndef CADL_CLI_H
#define CADL_CLI_H

#ifdef __cplusplus
extern "C" {
#endif

void cadl_cli_reset(void);
int cadl_cli_parse(const char *cmdline);
const char *cadl_cli_subcommand(void);
int cadl_cli_has_flag(const char *name);
const char *cadl_cli_flag(const char *name, const char *fallback);
int cadl_cli_flag_i32(const char *name, int fallback);
int cadl_cli_pos_count(void);
const char *cadl_cli_pos(int idx);
const char *cadl_cli_style(const char *text, int color_code, int bold);
void cadl_cli_table_reset(void);
int cadl_cli_table_add_row(const char *pipe_row);
const char *cadl_cli_table_render(void);
const char *cadl_cli_progress(const char *label, int current, int total, int width);

#ifdef __cplusplus
}
#endif

#ifndef CADL_CLI_NO_IMPL
#include "../src/cadl_cli_core.c"
#endif

#endif

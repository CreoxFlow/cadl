/* CADL Official Package: cadl-achievements
 * Local achievement/stats tracker + sorted leaderboard JSON store
 * with a clean C ABI seam for Steamworks/itch.io backends.
 */
#ifndef CADL_ACHIEVEMENTS_H
#define CADL_ACHIEVEMENTS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void        cadl_ach_reset(void);
int32_t     cadl_ach_define(const char *id, const char *title, const char *stat_name, int32_t threshold);
void        cadl_ach_set_stat(const char *stat_name, int32_t val);
void        cadl_ach_inc_stat(const char *stat_name, int32_t delta);
int32_t     cadl_ach_get_stat(const char *stat_name);
int32_t     cadl_ach_unlock(const char *id);
int32_t     cadl_ach_unlocked(const char *id);
float       cadl_ach_progress(const char *id);
int32_t     cadl_ach_unlocked_count(void);

/* Local Leaderboard (descending score order) */
int32_t     cadl_lb_submit(const char *board, const char *player, int32_t score);
int32_t     cadl_lb_count(const char *board);
const char *cadl_lb_rank_player(const char *board, int32_t rank_idx);
int32_t     cadl_lb_rank_score(const char *board, int32_t rank_idx);

/* JSON Persistence */
int32_t     cadl_ach_save_json(const char *path);
int32_t     cadl_ach_load_json(const char *path);

#ifdef __cplusplus
}
#endif

#ifndef CADL_ACHIEVEMENTS_NO_IMPL
#include "../src/cadl_achievements_core.c"
#endif

#endif /* CADL_ACHIEVEMENTS_H */

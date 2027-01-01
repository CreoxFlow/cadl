/* CADL Official Package: cadl-dialogue
 * Branching dialogue trees, multi-locale string tables, typewriter timing,
 * and quest/world flag state tracking.
 */
#ifndef CADL_DIALOGUE_H
#define CADL_DIALOGUE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void        cadl_dlg_reset(void);

/* Localization string table */
void        cadl_dlg_loc_set(const char *locale, const char *key, const char *text);
void        cadl_dlg_loc_use(const char *locale);
const char *cadl_dlg_loc_get(const char *key);

/* Quest / world flags */
void        cadl_dlg_set_flag(const char *name, int32_t val);
int32_t     cadl_dlg_get_flag(const char *name);

/* Branching dialogue graph */
int32_t     cadl_dlg_add_node(const char *speaker, const char *text_key);
int32_t     cadl_dlg_add_choice(int32_t from_node, const char *label_key, int32_t next_node,
                                const char *req_flag, const char *set_flag);
void        cadl_dlg_start(int32_t node_id);
int32_t     cadl_dlg_current_node(void);
const char *cadl_dlg_speaker(void);
const char *cadl_dlg_full_text(void);
int32_t     cadl_dlg_choice_count(void);
const char *cadl_dlg_choice_label(int32_t visible_idx);
int32_t     cadl_dlg_choose(int32_t visible_idx);

/* Typewriter reveal */
void        cadl_dlg_type_update(float dt, float chars_per_sec);
void        cadl_dlg_type_skip(void);
int32_t     cadl_dlg_type_done(void);
const char *cadl_dlg_visible_text(void);

#ifdef __cplusplus
}
#endif

#ifndef CADL_DIALOGUE_NO_IMPL
#include "../src/cadl_dialogue_core.c"
#endif

#endif /* CADL_DIALOGUE_H */

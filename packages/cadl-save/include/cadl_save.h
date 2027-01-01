/* CADL Official Package: cadl-save
 * Save slots, settings files, JSON & compressed binary serialization,
 * FNV-1a integrity checksums, and schema-version migration.
 */
#ifndef CADL_SAVE_H
#define CADL_SAVE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void        cadl_save_begin(int32_t schema_version);
void        cadl_save_set_version(int32_t schema_version);
int32_t     cadl_save_version(void);
int32_t     cadl_save_key_count(void);
int32_t     cadl_save_has_key(const char *key);

/* Typed writers */
void        cadl_save_set_int(const char *key, int32_t val);
void        cadl_save_set_float(const char *key, float val);
void        cadl_save_set_bool(const char *key, int32_t val);
void        cadl_save_set_str(const char *key, const char *val);
void        cadl_save_set_vec3(const char *key, float x, float y, float z);

/* Typed readers with default fallbacks */
int32_t     cadl_save_get_int(const char *key, int32_t def_val);
float       cadl_save_get_float(const char *key, float def_val);
int32_t     cadl_save_get_bool(const char *key, int32_t def_val);
const char *cadl_save_get_str(const char *key, const char *def_val);
float       cadl_save_get_vec3_x(const char *key, float def_val);
float       cadl_save_get_vec3_y(const char *key, float def_val);
float       cadl_save_get_vec3_z(const char *key, float def_val);

/* Schema-version migration helpers */
int32_t     cadl_save_migrate_rename(const char *old_key, const char *new_key);
int32_t     cadl_save_migrate_remove(const char *key);
void        cadl_save_migrate_default_int(const char *key, int32_t def_val);
void        cadl_save_migrate_default_float(const char *key, float def_val);
void        cadl_save_migrate_default_str(const char *key, const char *def_val);

/* JSON & Compressed Binary I/O */
int32_t     cadl_save_write_json(const char *path);
int32_t     cadl_save_load_json(const char *path);
int32_t     cadl_save_write_binary(const char *path, int32_t compress);
int32_t     cadl_save_load_binary(const char *path);
int32_t     cadl_save_last_bytes_written(void);

/* Save slot helpers */
const char *cadl_save_slot_path(const char *dir, int32_t slot, const char *ext);
int32_t     cadl_save_slot_exists(const char *dir, int32_t slot, const char *ext);
int32_t     cadl_save_slot_delete(const char *dir, int32_t slot, const char *ext);

#ifdef __cplusplus
}
#endif

#ifndef CADL_SAVE_NO_IMPL
#include "../src/cadl_save_core.c"
#endif

#endif /* CADL_SAVE_H */

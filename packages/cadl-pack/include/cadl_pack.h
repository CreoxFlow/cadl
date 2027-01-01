/* CADL Official Package: cadl-pack
 * Virtual filesystem & .pak asset bundler with compression, XOR encryption,
 * and FNV-1a integrity verification.
 */
#ifndef CADL_PACK_H
#define CADL_PACK_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Archive builder */
void        cadl_pak_build_begin(void);
int32_t     cadl_pak_build_add_text(const char *vpath, const char *text);
int32_t     cadl_pak_build_add_file(const char *vpath, const char *disk_path);
int32_t     cadl_pak_build_write(const char *pak_path, int32_t compress, uint32_t xor_key);

/* Virtual filesystem reader */
int32_t     cadl_pak_mount(const char *pak_path, uint32_t xor_key);
void        cadl_pak_unmount(void);
int32_t     cadl_pak_entry_count(void);
int32_t     cadl_pak_exists(const char *vpath);
int32_t     cadl_pak_entry_size(const char *vpath);
const char *cadl_pak_read_text(const char *vpath);

#ifdef __cplusplus
}
#endif

#ifndef CADL_PACK_NO_IMPL
#include "../src/cadl_pack_core.c"
#endif

#endif /* CADL_PACK_H */

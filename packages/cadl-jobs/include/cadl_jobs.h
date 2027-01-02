#ifndef CADL_JOBS_H
#define CADL_JOBS_H

#ifdef __cplusplus
extern "C" {
#endif

int cadl_jobs_init(int num_workers);
void cadl_jobs_shutdown(void);
int cadl_jobs_worker_count(void);
int cadl_jobs_cpu_count(void);
int cadl_jobs_run_batch(int total_items, int chunk_size);
int cadl_jobs_last_chunks_stolen(void);
int cadl_jobs_last_items_done(void);

#ifdef __cplusplus
}
#endif

#ifndef CADL_JOBS_NO_IMPL
#include "../src/cadl_jobs_core.c"
#endif

#endif
